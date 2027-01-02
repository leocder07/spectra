"""``VulnerabilityFeedPort`` backed by OSV.dev (Layer 4).

What leaves the machine: ecosystem, package name and version, then the ids of
matching advisories. No repository name, URL, path or source text is sent.

API: https://google.github.io/osv.dev/post-v1-querybatch (no key needed).
Failures never raise. They come back as SPEC-015 with the packages that got
no answer, so the report can say "not checked" instead of "clean".
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Final

import httpx

from spectra.entities.dependency_audit import Advisory, DependencyFinding, FeedResult, PackageRef
from spectra.entities.errors import ERRORS
from spectra.infrastructure.osv_records import advisories_for

if TYPE_CHECKING:
    from collections.abc import Iterator

_LOG = logging.getLogger("spectra.osv")

OSV_HOST: Final[str] = "api.osv.dev"
_BATCH_SIZE: Final[int] = 500
_MAX_PAGES: Final[int] = 10
_DETAIL_CONCURRENCY: Final[int] = 10
_REQUEST_TIMEOUT: Final[float] = 15.0
_TOTAL_TIMEOUT: Final[float] = 90.0
_ADVISORY_ID: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")

_Key = tuple[str, str, str]
_Json = dict[str, object]


class OsvAdapter:
    """Looks packages up in OSV.dev."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff_seconds: float = 0.5,
        total_timeout: float = _TOTAL_TIMEOUT,
    ) -> None:
        """Configure the client. ``transport`` lets tests run without a network."""
        self._transport = transport
        self._backoff = backoff_seconds
        self._total_timeout = total_timeout

    @property
    def host(self) -> str:
        """Host that receives the package names and versions."""
        return OSV_HOST

    async def lookup(self, packages: tuple[PackageRef, ...]) -> FeedResult:
        """Return advisories for ``packages``; see the module docstring for failures."""
        async with httpx.AsyncClient(
            base_url=f"https://{OSV_HOST}",
            headers={"User-Agent": "spectra-ai"},
            timeout=_REQUEST_TIMEOUT,
            transport=self._transport,
        ) as client:
            session = _LookupSession(client, self._backoff)
            try:
                async with asyncio.timeout(self._total_timeout):
                    await session.run(packages)
            except TimeoutError:
                session.fail("total time limit reached")
            return session.result(packages)


class _LookupSession:
    """State of one lookup, kept so partial answers survive a failure."""

    def __init__(self, client: httpx.AsyncClient, backoff: float) -> None:
        self._client = client
        self._backoff = backoff
        self._ids: dict[_Key, set[str]] = {}
        self._answered: set[_Key] = set()
        self._records: dict[str, _Json] = {}
        self._has_failed = False

    def fail(self, reason: str) -> None:
        """Mark the lookup as incomplete."""
        self._has_failed = True
        _LOG.warning("%s: %s (%s)", ERRORS["SPEC-015"].code, ERRORS["SPEC-015"].message, reason)

    async def run(self, packages: tuple[PackageRef, ...]) -> None:
        """Query every distinct package version, then fetch the matching records."""
        keys = list(dict.fromkeys(_key(p) for p in packages))
        for start in range(0, len(keys), _BATCH_SIZE):
            await self._query_batch(keys[start : start + _BATCH_SIZE])
        gate = asyncio.Semaphore(_DETAIL_CONCURRENCY)
        ids = sorted({advisory_id for found in self._ids.values() for advisory_id in found})
        await asyncio.gather(*(self._fetch_record(advisory_id, gate) for advisory_id in ids))

    async def _query_batch(self, keys: list[_Key]) -> None:
        pending: list[tuple[_Key, str]] = [(key, "") for key in keys]
        for _ in range(_MAX_PAGES):
            body = await self._request("POST", "/v1/querybatch", {"queries": [_query(*item) for item in pending]})
            results = body.get("results") if body else None
            if not isinstance(results, list) or len(results) != len(pending):
                self.fail("no usable answer to a package query")
                return
            pending = list(self._absorb(pending, results))
            if not pending:
                return
        self.fail("too many result pages")

    def _absorb(self, pending: list[tuple[_Key, str]], results: list[object]) -> Iterator[tuple[_Key, str]]:
        """Store one page of ids; yield the queries that have another page."""
        for (key, _), result in zip(pending, results, strict=True):
            entry = result if isinstance(result, dict) else {}
            vulns = entry.get("vulns") or []
            found = {str(v.get("id")) for v in vulns if isinstance(v, dict)}
            self._ids.setdefault(key, set()).update(i for i in found if _ADVISORY_ID.fullmatch(i))
            token = entry.get("next_page_token")
            if token:
                yield key, str(token)
            else:
                self._answered.add(key)

    async def _fetch_record(self, advisory_id: str, gate: asyncio.Semaphore) -> None:
        async with gate:
            record = await self._request("GET", f"/v1/vulns/{advisory_id}", None)
        if record is None or record.get("id") != advisory_id:
            self.fail("an advisory record could not be fetched")
            return
        self._records[advisory_id] = record

    async def _request(self, method: str, path: str, payload: _Json | None) -> _Json | None:
        """Send one request, retrying 429, 5xx and transport errors."""
        for attempt in range(ERRORS["SPEC-015"].max_retries + 1):
            if attempt:
                await asyncio.sleep(self._backoff * 2 ** (attempt - 1))
            try:
                response = await self._client.request(method, path, json=payload)
            except httpx.HTTPError as exc:
                _LOG.debug("OSV request failed: %s", type(exc).__name__)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                continue
            return _json_object(response)
        return None

    def result(self, packages: tuple[PackageRef, ...]) -> FeedResult:
        """Build the result. A matched id with no record is still a finding."""
        findings: list[DependencyFinding] = []
        for package in packages:
            ids = sorted(self._ids.get(_key(package), ()))
            records = [self._records.get(i, {"id": i}) for i in ids]
            advisories: tuple[Advisory, ...] = advisories_for(package, records)
            findings.extend(DependencyFinding(package=package, advisory=a) for a in advisories)
        return FeedResult(
            findings=tuple(findings),
            unanswered=tuple(p for p in packages if _key(p) not in self._answered),
            error=ERRORS["SPEC-015"] if self._has_failed else None,
        )


def _key(package: PackageRef) -> _Key:
    return package.ecosystem, package.name, package.version


def _query(key: _Key, page_token: str) -> _Json:
    ecosystem, name, version = key
    query: _Json = {"package": {"ecosystem": ecosystem, "name": name}, "version": version}
    return {**query, "page_token": page_token} if page_token else query


def _json_object(response: httpx.Response) -> _Json | None:
    if response.status_code != 200:
        _LOG.debug("OSV answered HTTP %s", response.status_code)
        return None
    try:
        body = response.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


__all__ = ["OSV_HOST", "OsvAdapter"]
