"""Lockfile parsers for ``--check-deps``. Layer 2: pure functions, no I/O.

Each parser takes ``(path, text)`` and returns a :class:`ParsedFile`. Only
exact versions that the lockfile ties to a public registry become packages;
everything else becomes an unchecked entry. Parsers raise ``ValueError`` for
a file they cannot understand, and the caller reports it as unread.

Go uses ``go.mod``, not ``go.sum``: ``go.sum`` also lists versions the build
does not select, which would produce false matches.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from urllib.parse import urlparse

from spectra.entities.dependency_audit import PackageEcosystem, PackageRef, UncheckedDependency, UncheckedReason
from spectra.use_cases.ai_lint_text import sanitize_untrusted

_PUBLIC_HOSTS = frozenset({"pypi.org", "files.pythonhosted.org", "registry.npmjs.org", "registry.yarnpkg.com"})
_UV_LOCAL_SOURCES = frozenset({"editable", "virtual", "directory"})
_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+!_-]{0,127}")
_NAMES: dict[PackageEcosystem, re.Pattern[str]] = {
    "PyPI": re.compile(r"[a-z0-9]([a-z0-9-]{0,198}[a-z0-9])?"),
    "npm": re.compile(r"(@[A-Za-z0-9_.~-]{1,100}/)?[A-Za-z0-9_.~-]{1,214}"),
    "Go": re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(/[A-Za-z0-9._~-]+)*"),
}
_REQUIREMENT = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)")
_EXACT_PIN = re.compile(r"==\s*([^\s,*=]+)")
_INDEX_OPTION = re.compile(r"(?:-i|--index-url|--extra-index-url|-f|--find-links)[\s=]+(\S+)")
_INCLUDE_OPTION = re.compile(r"(?:-r|--requirement)[\s=]*(\S+)")
_PNPM_NAME = re.compile(r"/?((?:@[^/@:]+/)?[^/@:]+)")
_UNNAMED = "(unnamed URL or path)"
"""Shown instead of the line itself, which could hold credentials."""
_PNPM_KEY = re.compile(r"/?((?:@[^/@]+/)?[^/@]+)[@/]([^(_]+)(?:[(_].*)?")
_GO_VERSION = re.compile(r"(\d+)\.(\d+)")
_GO_FULL_GRAPH = (1, 17)
"""From this ``go`` directive on, go.mod lists indirect dependencies too."""


@dataclass
class ParsedFile:
    """Accumulates what one file declares; ``add`` decides checked vs unchecked."""

    path: str
    ecosystem: PackageEcosystem
    packages: list[PackageRef] = field(default_factory=list)
    unchecked: list[UncheckedDependency] = field(default_factory=list)
    problem: str = ""

    def add(self, name: str, version: str) -> None:
        """Record an exact public version, or skip it when it is malformed."""
        name = normalize_name(self.ecosystem, name)
        if not (_NAMES[self.ecosystem].fullmatch(name) and _VERSION.fullmatch(version)):
            self.skip(name, "no-exact-version")
            return
        ref = PackageRef(ecosystem=self.ecosystem, name=name, version=version, file_path=self.path)
        self.packages.append(ref)

    def skip(self, name: str, reason: UncheckedReason) -> None:
        """Record a dependency that will not be looked up."""
        shown = sanitize_untrusted(normalize_name(self.ecosystem, name))
        self.unchecked.append(UncheckedDependency(name=shown, file_path=self.path, reason=reason))


def normalize_name(ecosystem: PackageEcosystem, name: str) -> str:
    """Return the registry's canonical spelling (PEP 503 for PyPI)."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "PyPI" else name


def is_public_registry(url: object) -> bool:
    """Return True when ``url`` is an HTTPS URL on a known public registry."""
    if not isinstance(url, str):
        return False
    try:
        parts = urlparse(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.hostname in _PUBLIC_HOSTS


# ── Python ─────────────────────────────────────────────────────


def parse_uv_lock(path: str, text: str) -> ParsedFile:
    """Parse ``uv.lock``. Every package records its source, so nothing is assumed."""
    out = ParsedFile(path, "PyPI")
    packages = tomllib.loads(text).get("package", [])
    for entry in _dicts(packages):
        source = entry.get("source")
        source = source if isinstance(source, dict) else {}
        if _UV_LOCAL_SOURCES & source.keys():
            continue
        name, version = str(entry.get("name", "")), str(entry.get("version", ""))
        if is_public_registry(source.get("registry")):
            out.add(name, version)
        else:
            out.skip(name, "not-from-public-registry")
    return out


def parse_requirements(path: str, text: str) -> ParsedFile:
    """Parse a pip requirements file; only ``==`` pins are exact versions.

    A custom index makes the origin of every line unknowable, so the whole
    file is treated as private.
    """
    out = ParsedFile(path, "PyPI")
    lines = [_strip_comment(line) for line in re.sub(r"\\\r?\n", " ", text).splitlines()]
    indexes = [m.group(1) for line in lines if (m := _INDEX_OPTION.match(line))]
    is_private = not all(is_public_registry(url) for url in indexes)
    for line in lines:
        if match := _REQUIREMENT.fullmatch(line):
            _add_requirement(out, (match.group(1), match.group(2)), is_private=is_private)
        elif line.startswith(("-e", "--editable", ".", "/", "git+", "http")):
            out.skip(_UNNAMED, "not-from-public-registry")
        elif (include := _INCLUDE_OPTION.match(line)) and parser_for(include.group(1)) is None:
            out.problem = "includes a file whose name is not recognised"
    return out


def _strip_comment(line: str) -> str:
    return re.sub(r"(^|\s)#.*", "", line).strip()


def _add_requirement(out: ParsedFile, requirement: tuple[str, str], *, is_private: bool) -> None:
    name, rest = requirement
    if is_private or rest.startswith(("@", ":", "/", "+")):
        out.skip(name, "not-from-public-registry")
        return
    spec = re.split(r";|\s--", rest, maxsplit=1)[0].strip()
    pin = _EXACT_PIN.fullmatch(spec.strip("()"))
    if pin:
        out.add(name, pin.group(1))
    else:
        out.skip(name, "no-exact-version")


# ── npm ────────────────────────────────────────────────────────


def parse_package_lock(path: str, text: str) -> ParsedFile:
    """Parse ``package-lock.json`` v2/v3. v1 (npm 6) has no flat package list."""
    doc = json.loads(text)
    packages = doc.get("packages") if isinstance(doc, dict) else None
    if not isinstance(packages, dict):
        msg = "lockfileVersion 1 is not supported; regenerate it with npm 7 or later"
        raise ValueError(msg)
    out = ParsedFile(path, "npm")
    for key, entry in packages.items():
        _, marker, installed_as = key.rpartition("node_modules/")
        if not marker or not isinstance(entry, dict) or entry.get("link"):
            continue
        name = str(entry.get("name") or installed_as)
        if is_public_registry(entry.get("resolved")):
            out.add(name, str(entry.get("version", "")))
        else:
            out.skip(name, "not-from-public-registry")
    return out


def parse_pnpm_lock(path: str, text: str) -> ParsedFile:
    """Parse the ``packages:`` keys of ``pnpm-lock.yaml`` (v5 to v9).

    Read line by line instead of through a YAML loader: the file is machine
    written with fixed indentation, and can be tens of megabytes.
    """
    if not re.search(r"^lockfileVersion:", text, re.MULTILINE):
        msg = "no lockfileVersion"
        raise ValueError(msg)
    out = ParsedFile(path, "npm")
    for key, body in _pnpm_entries(text):
        match = _PNPM_KEY.fullmatch(key)
        tarball = re.search(r"tarball: ['\"]?([^\s,'\"}]+)", body)
        is_foreign = ":" in key or (tarball is not None and not is_public_registry(tarball.group(1)))
        if is_foreign or match is None:
            named = _PNPM_NAME.match(key)
            out.skip(named.group(1) if named else _UNNAMED, "not-from-public-registry")
        else:
            out.add(match.group(1), match.group(2))
    return out


def _pnpm_entries(text: str) -> Iterator[tuple[str, str]]:
    """Yield ``(key, body)`` for each entry of the top-level ``packages`` map."""
    section = re.search(r"^packages:\s*\n(.*?)(?=^\S|\Z)", text, re.MULTILINE | re.DOTALL)
    if section is None:
        return
    for chunk in re.split(r"^  (?=[^\s#])", section.group(1), flags=re.MULTILINE)[1:]:
        head, _, body = chunk.partition("\n")
        key = head.strip().removesuffix("{}").strip().removesuffix(":")
        yield key.strip("'\""), body


# ── Go ─────────────────────────────────────────────────────────


def parse_go_mod(path: str, text: str) -> ParsedFile:
    """Parse ``go.mod`` requirements, following ``replace`` directives."""
    out = ParsedFile(path, "Go")
    lines = list(_go_directives(text))
    replaced = {tokens[1]: tokens[tokens.index("=>") + 1 :] for tokens in lines if _is_replace(tokens)}
    for tokens in lines:
        if tokens[0] == "require" and len(tokens) == 3:
            _add_go_module(out, (tokens[1], tokens[2]), replaced.get(tokens[1]))
    if not _lists_full_graph(lines):
        out.problem = "go directive below 1.17, so indirect modules are not listed"
    return out


def _go_directives(text: str) -> Iterator[list[str]]:
    """Yield each directive as tokens, with block forms expanded."""
    block = ""
    for raw in text.splitlines():
        tokens = [token.strip('"`') for token in raw.split("//", 1)[0].split()]
        if not tokens:
            continue
        if tokens == [")"]:
            block = ""
        elif tokens[-1] == "(":
            block = tokens[0]
        else:
            yield [block, *tokens] if block else tokens


def _is_replace(tokens: list[str]) -> bool:
    return tokens[0] == "replace" and len(tokens) > 3 and "=>" in tokens[2:-1]


def _add_go_module(out: ParsedFile, module: tuple[str, str], replacement: list[str] | None) -> None:
    name, version = module
    if replacement is not None:
        if len(replacement) != 2:
            out.skip(name, "not-from-public-registry")
            return
        name, version = replacement
    out.add(name, version.removeprefix("v"))


def _lists_full_graph(lines: list[list[str]]) -> bool:
    for tokens in lines:
        if tokens[0] == "go" and len(tokens) == 2 and (match := _GO_VERSION.match(tokens[1])):
            return (int(match.group(1)), int(match.group(2))) >= _GO_FULL_GRAPH
    return False


# ── Declared dependencies (manifests) ──────────────────────────


def declared_python(text: str) -> tuple[str, ...]:
    """Return dependency names declared in ``pyproject.toml`` (PEP 621, 735, Poetry)."""
    doc = tomllib.loads(text)
    project, poetry = _table(doc, "project"), _table(_table(doc, "tool"), "poetry")
    specs = list(_strings(project.get("dependencies")))
    for group in (_table(project, "optional-dependencies"), _table(doc, "dependency-groups")):
        specs.extend(spec for value in group.values() for spec in _strings(value))
    names = [match.group(1) for spec in specs if (match := _REQUIREMENT.match(spec.strip()))]
    names.extend(_table(poetry, "dependencies"))
    for poetry_group in _table(poetry, "group").values():
        names.extend(_table(poetry_group, "dependencies"))
    return tuple(name for name in names if name.lower() != "python")


def declared_npm(text: str) -> tuple[str, ...]:
    """Return dependency names declared in ``package.json``."""
    doc = json.loads(text)
    sections = ("dependencies", "devDependencies", "optionalDependencies")
    return tuple(name for section in sections for name in _table(doc, section))


def private_npm_scopes(text: str) -> tuple[str, ...]:
    """Return name globs that an ``.npmrc`` routes to a non-public registry."""
    globs: list[str] = []
    for line in text.splitlines():
        key, _, url = (part.strip() for part in line.partition("="))
        if key == "registry" and not is_public_registry(url):
            globs.append("*")
        elif key.startswith("@") and key.endswith(":registry") and not is_public_registry(url):
            globs.append(f"{key.removesuffix(':registry')}/*")
    return tuple(globs)


def _table(value: object, key: str) -> dict[str, object]:
    child = value.get(key) if isinstance(value, dict) else None
    return child if isinstance(child, dict) else {}


def _dicts(value: object) -> Iterable[dict[str, object]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _strings(value: object) -> Iterable[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


# ── File name → parser ─────────────────────────────────────────

LockfileParser = Callable[[str, str], ParsedFile]

_LOCKFILES: dict[str, LockfileParser] = {
    "uv.lock": parse_uv_lock,
    "package-lock.json": parse_package_lock,
    "npm-shrinkwrap.json": parse_package_lock,
    "pnpm-lock.yaml": parse_pnpm_lock,
    "go.mod": parse_go_mod,
}
_REQUIREMENTS_FILE = re.compile(r"(^|/)(requirements[^/]*\.(txt|lock)|requirements/[^/]+\.txt)$")
UNSUPPORTED_LOCKFILES = frozenset(
    {
        "poetry.lock",
        "pdm.lock",
        "Pipfile.lock",
        "pylock.toml",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
        "Cargo.lock",
        "Gemfile.lock",
        "composer.lock",
        "gradle.lockfile",
        "pom.xml",
        "packages.lock.json",
    }
)


def parser_for(path: str) -> LockfileParser | None:
    """Return the parser for ``path``, or ``None`` when it is not a lockfile we read."""
    if _REQUIREMENTS_FILE.search(path):
        return parse_requirements
    return _LOCKFILES.get(path.rsplit("/", 1)[-1])


__all__ = [
    "UNSUPPORTED_LOCKFILES",
    "LockfileParser",
    "ParsedFile",
    "declared_npm",
    "declared_python",
    "is_public_registry",
    "normalize_name",
    "parse_go_mod",
    "parse_package_lock",
    "parse_pnpm_lock",
    "parse_requirements",
    "parse_uv_lock",
    "parser_for",
    "private_npm_scopes",
]
