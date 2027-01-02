"""Lockfile parsing and the rules on what may be sent to an advisory feed."""

from __future__ import annotations

import json

import pytest

from spectra.entities.dependency_audit import (
    Advisory,
    DependencyFinding,
    DependencyInventory,
    FeedResult,
    PackageRef,
)
from spectra.entities.errors import ERRORS
from spectra.use_cases.dependency_audit import audit_dependencies, build_inventory

_NPM = "https://registry.npmjs.org"


def _inventory(files: dict[str, str], exclude: tuple[str, ...] = ()) -> DependencyInventory:
    return build_inventory(files, files.__getitem__, exclude)


def _sent(inventory: DependencyInventory) -> set[tuple[str, str]]:
    return {(p.name, p.version) for p in inventory.packages}


def _reasons(inventory: DependencyInventory) -> dict[str, str]:
    return {u.name: u.reason for u in inventory.unchecked}


def _package_lock(packages: dict[str, object]) -> str:
    return json.dumps({"lockfileVersion": 3, "packages": packages})


def test_uv_lock_sends_only_pypi_packages() -> None:
    lock = """
version = 1
[[package]]
name = "my-app"
version = "0.1.0"
source = { editable = "." }
[[package]]
name = "jinja2"
version = "2.4.1"
source = { registry = "https://pypi.org/simple" }
[[package]]
name = "acme-internal"
version = "3.0"
source = { registry = "https://pypi.acme.example/simple" }
[[package]]
name = "forked"
version = "1.0"
source = { git = "https://github.com/acme/forked?rev=1" }
"""
    inventory = _inventory({"uv.lock": lock})
    assert _sent(inventory) == {("jinja2", "2.4.1")}
    assert _reasons(inventory) == {
        "acme-internal": "not-from-public-registry",
        "forked": "not-from-public-registry",
    }


def test_requirements_pins_hashes_extras_and_markers() -> None:
    text = """# header
Jinja2[i18n]==2.4.1 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
zope.interface == 5.0 ; python_version < "3.13"
requests>=2.0
django==4.*
flask
two==1.0,!=1.1
"""
    inventory = _inventory({"requirements-dev.txt": text})
    assert _sent(inventory) == {("jinja2", "2.4.1"), ("zope-interface", "5.0")}
    assert _reasons(inventory) == dict.fromkeys(("requests", "django", "flask", "two"), "no-exact-version")


@pytest.mark.parametrize("option", ["--index-url", "--extra-index-url", "-i", "--find-links"])
def test_requirements_with_a_custom_index_send_nothing(option: str) -> None:
    inventory = _inventory({"requirements.txt": f"{option} https://pypi.acme.example/simple\nsecret-lib==1.0\n"})
    assert inventory.packages == ()
    assert _reasons(inventory) == {"secret-lib": "not-from-public-registry"}


def test_requirement_urls_are_not_sent_and_credentials_are_not_shown() -> None:
    text = "-e git+https://user:hunter2@git.example/x.git\nlib @ https://user:hunter2@host/lib.whl\n"
    inventory = _inventory({"requirements.txt": text})
    assert inventory.packages == ()
    assert len(inventory.unchecked) == 2
    assert "hunter2" not in inventory.model_dump_json()


def test_requirements_include_of_an_unrecognised_file_is_reported() -> None:
    inventory = _inventory({"requirements.txt": "-r deps/base.txt\n-r requirements-dev.txt\n"})
    assert inventory.unread_files == ("requirements.txt: includes a file whose name is not recognised",)


def test_package_lock_nested_scoped_aliased_and_private() -> None:
    lock = _package_lock(
        {
            "": {"name": "root", "version": "1.0.0"},
            "packages/web": {"version": "1.0.0"},
            "node_modules/web": {"link": True, "resolved": "packages/web"},
            "node_modules/a/node_modules/@babel/core": {"version": "7.0.0", "resolved": f"{_NPM}/@babel/core/-/c.tgz"},
            "node_modules/alias": {"name": "lodash", "version": "4.17.15", "resolved": f"{_NPM}/lodash/-/l.tgz"},
            "node_modules/@acme/x": {"version": "1.0.0", "resolved": "https://npm.acme.example/x.tgz"},
            "node_modules/spoof": {"version": "1.0.0", "resolved": "https://registry.npmjs.org.evil.example/x.tgz"},
            "node_modules/unknown": {"version": "1.0.0"},
        }
    )
    inventory = _inventory({"package-lock.json": lock})
    assert _sent(inventory) == {("@babel/core", "7.0.0"), ("lodash", "4.17.15")}
    assert _reasons(inventory) == dict.fromkeys(("@acme/x", "spoof", "unknown"), "not-from-public-registry")


def test_package_lock_v1_is_unread_not_clean() -> None:
    inventory = _inventory({"package-lock.json": '{"lockfileVersion": 1, "dependencies": {}}'})
    assert "lockfileVersion 1" in inventory.unread_files[0]


@pytest.mark.parametrize(
    ("scoped", "plain"),
    [
        ("'@babel/core@7.0.0'", "lodash@4.17.15"),
        ("/@babel/core@7.0.0(react@18.0.0)", "/lodash@4.17.15"),
        ("/@babel/core/7.0.0_react@18.0.0", "/lodash/4.17.15"),
    ],
)
def test_pnpm_lock_key_formats(scoped: str, plain: str) -> None:
    lock = f"""lockfileVersion: '9.0'

importers:
  .:
    dependencies:
      ignored:
        specifier: ^1.0.0

packages:

  {scoped}:
    resolution: {{integrity: sha512-a}}
    peerDependencies:
      react: ^18

  {plain}:
    resolution: {{integrity: sha512-b}}

  forked@https://codeload.github.com/acme/forked/tar.gz/abc:
    resolution: {{tarball: https://codeload.github.com/acme/forked/tar.gz/abc}}

  '@acme/x@1.0.0':
    resolution: {{integrity: sha512-c, tarball: https://npm.acme.example/x.tgz}}

snapshots:

  notapackage@9.9.9: {{}}
"""
    inventory = _inventory({"pnpm-lock.yaml": lock})
    assert _sent(inventory) == {("@babel/core", "7.0.0"), ("lodash", "4.17.15")}
    assert _reasons(inventory) == dict.fromkeys(("forked", "@acme/x"), "not-from-public-registry")


def test_npmrc_private_scope_is_not_sent() -> None:
    files = {
        ".npmrc": "@acme:registry=https://npm.acme.example\n",
        "pnpm-lock.yaml": (
            "lockfileVersion: '9.0'\npackages:\n  '@acme/x@1.0.0':\n    a: b\n  lodash@4.17.15:\n    a: b\n"
        ),
    }
    inventory = _inventory(files)
    assert _sent(inventory) == {("lodash", "4.17.15")}
    assert _reasons(inventory) == {"@acme/x": "not-from-public-registry"}


def test_npmrc_private_default_registry_sends_no_npm_package() -> None:
    files = {
        ".npmrc": "registry = https://npm.acme.example\n",
        "pnpm-lock.yaml": "lockfileVersion: '9.0'\npackages:\n  lodash@4.17.15:\n    a: b\n",
    }
    assert _inventory(files).packages == ()


def test_go_mod_blocks_and_replacements() -> None:
    text = """module example.com/app
go 1.22
require github.com/gin-gonic/gin v1.6.0
require (
\tgolang.org/x/text v0.3.0 // indirect
\tgithub.com/acme/local v1.0.0
\tgithub.com/old/mod v1.0.0
)
replace github.com/acme/local => ../local
replace github.com/old/mod v1.0.0 => github.com/new/mod v1.2.3
"""
    inventory = _inventory({"go.mod": text})
    assert _sent(inventory) == {
        ("github.com/gin-gonic/gin", "1.6.0"),
        ("golang.org/x/text", "0.3.0"),
        ("github.com/new/mod", "1.2.3"),
    }
    assert _reasons(inventory) == {"github.com/acme/local": "not-from-public-registry"}
    assert inventory.unread_files == ()


def test_old_go_mod_says_indirect_modules_are_missing() -> None:
    inventory = _inventory({"go.mod": "module x\ngo 1.16\nrequire github.com/a/b v1.0.0\n"})
    assert "indirect modules are not listed" in inventory.unread_files[0]


def test_declared_but_unlocked_dependencies_are_listed() -> None:
    files = {
        "pyproject.toml": (
            '[project]\ndependencies = ["Jinja2>=2", "httpx"]\n[dependency-groups]\ndev = ["pytest"]\n'
            '[tool.poetry.dependencies]\npython = "^3.12"\nrich = "*"\n'
        ),
        "requirements.txt": "jinja2==2.4.1\n",
        "web/package.json": '{"dependencies": {"react": "^18"}}',
    }
    assert _reasons(_inventory(files)) == dict.fromkeys(("httpx", "pytest", "rich", "react"), "no-exact-version")


def test_unsupported_and_broken_files_are_reported() -> None:
    files = {"poetry.lock": "", "uv.lock": "not [ toml", "package.json": "[" * 200_000, "requirements.txt": "a==1\n"}
    inventory = _inventory(files)
    assert _sent(inventory) == {("a", "1")}
    assert {line.split(":")[0] for line in inventory.unread_files} == {"poetry.lock", "uv.lock", "package.json"}


def test_vendored_node_modules_are_ignored() -> None:
    assert _inventory({"node_modules/x/package.json": '{"dependencies": {"y": "1"}}'}) == DependencyInventory()


def test_exclude_globs_keep_names_local() -> None:
    inventory = _inventory({"requirements.txt": "acme-core==1.0\nflask==1.0\n"}, ("ACME-*",))
    assert _sent(inventory) == {("flask", "1.0")}
    assert _reasons(inventory) == {"acme-core": "excluded"}


def test_odd_versions_and_names_are_never_sent() -> None:
    lock = _package_lock(
        {
            "node_modules/bad name\u202e": {"version": "1.0.0", "resolved": f"{_NPM}/x.tgz"},
            "node_modules/ok": {"version": "1.0.0 secret text", "resolved": f"{_NPM}/x.tgz"},
        }
    )
    inventory = _inventory({"package-lock.json": lock})
    assert inventory.packages == ()
    assert "\u202e" not in "".join(_reasons(inventory))


class _Feed:
    host = "feed.example"

    def __init__(self, result: FeedResult) -> None:
        self.result = result
        self.calls = 0

    async def lookup(self, packages: tuple[PackageRef, ...]) -> FeedResult:
        self.calls += 1
        return self.result


def _ref(name: str) -> PackageRef:
    return PackageRef(ecosystem="npm", name=name, version="1.0.0", file_path="package-lock.json")


async def test_status_complete_and_malicious_first() -> None:
    findings = (
        DependencyFinding(package=_ref("a"), advisory=Advisory(id="GHSA-1", severity="critical")),
        DependencyFinding(package=_ref("b"), advisory=Advisory(id="GHSA-2")),
        DependencyFinding(package=_ref("c"), advisory=Advisory(id="MAL-1", severity="critical", is_malicious=True)),
    )
    inventory = DependencyInventory(packages=(_ref("a"), _ref("b"), _ref("c")), files_read=("package-lock.json",))
    report = await audit_dependencies(inventory, _Feed(FeedResult(findings=findings)))
    assert (report.status, report.packages_checked) == ("complete", 3)
    assert [f.advisory.id for f in report.findings] == ["MAL-1", "GHSA-1", "GHSA-2"]


async def test_unanswered_packages_are_not_checked_not_clean() -> None:
    inventory = DependencyInventory(packages=(_ref("a"), _ref("b")))
    partial = await audit_dependencies(inventory, _Feed(FeedResult((), (_ref("b"),), ERRORS["SPEC-015"])))
    assert (partial.status, partial.packages_checked, partial.error_code) == ("partial", 1, "SPEC-015")
    assert partial.unchecked[0].reason == "feed-unavailable"
    failed = await audit_dependencies(inventory, _Feed(FeedResult((), inventory.packages, ERRORS["SPEC-015"])))
    assert (failed.status, failed.packages_checked) == ("failed", 0)


async def test_feed_is_not_called_without_packages() -> None:
    feed = _Feed(FeedResult())
    report = await audit_dependencies(_inventory({"poetry.lock": ""}), feed)
    assert feed.calls == 0
    assert report.status == "partial"
