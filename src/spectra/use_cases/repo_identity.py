"""One stable identity for a repository, derived from where it lives.

History rows and cached reports are filed under this value, and the CLI
looks them up with it. It must not depend on the repo's files: a digest of
the file list changes whenever a file is added, and two repos with the same
file names would share it.
"""

from __future__ import annotations

import os
from hashlib import blake2b
from urllib.parse import urlsplit

from spectra.use_cases.interfaces import is_local_path

REPO_IDENTITY_HEX_LEN = 32
_FILE_SCHEME = "file://"
_HEX_DIGITS = frozenset("0123456789abcdef")


def repo_identity(source: str) -> str:
    """Return the 32-hex identity of a repo URL or local path.

    Spellings of one address agree: a trailing ``/`` or ``.git``, the case
    of the host, and credentials in the URL make no difference. A local path
    is resolved first, so ``.`` means the current directory's repo.
    """
    return blake2b(_canonical_address(source).encode("utf-8", "surrogatepass"), digest_size=16).hexdigest()


def resolve_repo_identity(reference: str) -> str:
    """Accept a URL, a path or an identity that is already 32-hex."""
    if len(reference) == REPO_IDENTITY_HEX_LEN and _HEX_DIGITS.issuperset(reference):
        return reference
    return repo_identity(reference)


def is_relative_source(source: str) -> bool:
    """Return True when ``source`` depends on the current directory or on whose home ``~`` is."""
    path = source.strip().removeprefix(_FILE_SCHEME)
    return "://" not in path and not path.startswith(("/", "git@"))


def _canonical_address(source: str) -> str:
    """Reduce ``source`` to the one spelling that gets hashed."""
    address = source.strip()
    if is_local_path(address):
        return os.path.realpath(os.path.expanduser(address.removeprefix(_FILE_SCHEME)))
    trimmed = address.rstrip("/").removesuffix(".git")
    scheme, separator, _ = trimmed.partition("://")
    if not separator:
        return trimmed
    parts = urlsplit(trimmed)
    host = parts.netloc.rpartition("@")[2].lower()
    return f"{scheme.lower()}://{host}{parts.path}"


__all__ = [
    "REPO_IDENTITY_HEX_LEN",
    "is_relative_source",
    "repo_identity",
    "resolve_repo_identity",
]
