"""OSV adapter against a scripted transport. No request leaves the process."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest

from spectra.entities.dependency_audit import FeedResult, PackageRef
from spectra.infrastructure.lockfile_reader import LockfileReader
from spectra.infrastructure.osv_adapter import OsvAdapter
from spectra.infrastructure.osv_records import advisories_for

_JINJA = PackageRef(ecosystem="PyPI", name="jinja2", version="2.4.1", file_path="uv.lock")
_LODASH = PackageRef(ecosystem="npm", name="lodash", version="4.17.15", file_path="web/package-lock.json")


def _record(advisory_id: str, **extra: object) -> dict[str, object]:
    affected = {
        "package": {"ecosystem": "PyPI", "name": "Jinja2"},
        "ranges": [
            {"type": "GIT", "events": [{"fixed": "deadbeef"}]},
            {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "2.10.1"}]},
        ],
    }
    return {"id": advisory_id, "summary": f"summary of {advisory_id}", "affected": [affected], **extra}


class _Osv:
    """Answers like OSV: ``vulns`` maps package name to ids, ``records`` id to record."""

    def __init__(self, vulns: dict[str, list[str]], records: dict[str, dict[str, object]]) -> None:
        self.vulns = vulns
        self.records = records
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1/querybatch":
            names = [q["package"]["name"] for q in json.loads(request.content)["queries"]]
            results = [{"vulns": [{"id": i} for i in self.vulns[n]]} if self.vulns.get(n) else {} for n in names]
            return httpx.Response(200, json={"results": results})
        record = self.records.get(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json=record) if record else httpx.Response(404)


async def _lookup(handler: object, *packages: PackageRef) -> FeedResult:
    transport = httpx.MockTransport(handler)  # type: ignore[arg-type]
    return await OsvAdapter(transport=transport, backoff_seconds=0).lookup(packages)


async def test_match_carries_severity_summary_and_registry_fix() -> None:
    osv = _Osv({"jinja2": ["GHSA-1"]}, {"GHSA-1": _record("GHSA-1", database_specific={"severity": "MODERATE"})})
    result = await _lookup(osv, _JINJA, _LODASH)
    assert result.error is None
    assert result.unanswered == ()
    (finding,) = result.findings
    assert finding.package == _JINJA
    assert (finding.advisory.severity, finding.advisory.fixed_versions) == ("medium", ("2.10.1",))


@pytest.mark.parametrize(
    ("locked", "fixes", "shown"),
    [
        ("1.2.0", ["1.2.6", "0.2.4"], ("1.2.6",)),
        ("1.10.0", ["1.9.9", "1.10.1"], ("1.10.1",)),
        ("2.0", ["2.0.0", "2.0.1"], ("2.0.0", "2.0.1")),
        ("v1.2.0", ["1.1.9", "1.2.3"], ("1.2.3",)),
        ("3.0", ["1!2.0", "unknown"], ("1!2.0", "unknown")),
    ],
)
def test_fix_older_than_the_locked_version_is_left_out(locked: str, fixes: list[str], shown: tuple[str, ...]) -> None:
    affected = {
        "package": {"ecosystem": "npm", "name": "minimist"},
        "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": fix}]} for fix in fixes],
    }
    package = PackageRef(ecosystem="npm", name="minimist", version=locked, file_path="package-lock.json")
    (advisory,) = advisories_for(package, [{"id": "GHSA-x", "affected": [affected]}])
    assert advisory.fixed_versions == shown


async def test_request_holds_only_ecosystem_name_and_version() -> None:
    osv = _Osv({}, {})
    await _lookup(osv, _LODASH)
    (request,) = osv.requests
    assert str(request.url) == "https://api.osv.dev/v1/querybatch"
    assert json.loads(request.content) == {
        "queries": [{"package": {"ecosystem": "npm", "name": "lodash"}, "version": "4.17.15"}]
    }
    assert request.headers["user-agent"] == "spectra-ai"


async def test_same_version_in_two_files_is_asked_once_and_reported_twice() -> None:
    osv = _Osv({"lodash": ["GHSA-1"]}, {"GHSA-1": _record("GHSA-1")})
    result = await _lookup(osv, _LODASH, _LODASH.model_copy(update={"file_path": "api/package-lock.json"}))
    assert len(json.loads(osv.requests[0].content)["queries"]) == 1
    assert {f.package.file_path for f in result.findings} == {"web/package-lock.json", "api/package-lock.json"}


async def test_pages_are_followed_for_the_paged_query_only() -> None:
    bodies: list[list[dict[str, object]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=_record(request.url.path.rsplit("/", 1)[-1]))
        queries = json.loads(request.content)["queries"]
        bodies.append(queries)
        if len(bodies) == 1:
            return httpx.Response(200, json={"results": [{"vulns": [{"id": "A-1"}], "next_page_token": "t"}, {}]})
        return httpx.Response(200, json={"results": [{"vulns": [{"id": "A-2"}]}]})

    result = await _lookup(handler, _JINJA, _LODASH)
    assert [q.get("page_token") for q in bodies[1]] == ["t"]
    assert {f.advisory.id for f in result.findings} == {"A-1", "A-2"}
    assert result.error is None


async def test_transient_error_is_retried() -> None:
    osv, calls = _Osv({}, {}), 0

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503) if calls < 3 else osv(request)

    assert (await _lookup(flaky, _JINJA)).error is None
    assert calls == 3


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    "handler",
    [
        _refused,
        lambda _r: httpx.Response(500),
        lambda _r: httpx.Response(400, json={"message": "bad"}),
        lambda _r: httpx.Response(200, text="<html>captive portal</html>"),
        lambda _r: httpx.Response(200, json={"results": []}),
        lambda _r: httpx.Response(302, headers={"location": "https://evil.example"}),
    ],
)
async def test_unusable_answers_become_spec_015(handler: object) -> None:
    result = await _lookup(handler, _JINJA)
    assert result.error is not None
    assert result.error.code == "SPEC-015"
    assert result.unanswered == (_JINJA,)


async def test_missing_record_keeps_the_match_unrated() -> None:
    result = await _lookup(_Osv({"jinja2": ["GHSA-1"]}, {}), _JINJA)
    assert result.findings[0].advisory.severity is None
    assert result.error is not None
    assert result.unanswered == ()


async def test_ids_that_could_change_the_url_are_dropped() -> None:
    osv = _Osv({"jinja2": ["../../evil", "a?b"]}, {})
    assert (await _lookup(osv, _JINJA)).findings == ()
    assert len(osv.requests) == 1


async def test_total_time_limit() -> None:
    async def slow(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200)

    adapter = OsvAdapter(transport=httpx.MockTransport(slow), total_timeout=0.05)
    result = await adapter.lookup((_JINJA,))
    assert result.error is not None
    assert result.unanswered == (_JINJA,)


def test_aliased_records_merge_into_the_rated_one() -> None:
    records = [
        _record("PYSEC-1", aliases=["CVE-1"]),
        _record("OTHER-9"),
        _record("GHSA-1", aliases=["CVE-1"], database_specific={"severity": "HIGH"}),
    ]
    advisories = {a.id: a for a in advisories_for(_JINJA, records)}
    assert set(advisories) == {"GHSA-1", "OTHER-9"}
    assert advisories["GHSA-1"].aliases == ("CVE-1", "PYSEC-1")


def test_withdrawn_is_dropped_and_malicious_is_critical() -> None:
    records = [_record("GHSA-1", withdrawn="2026-01-01T00:00:00Z"), _record("MAL-1")]
    (advisory,) = advisories_for(_JINJA, records)
    assert (advisory.id, advisory.severity, advisory.is_malicious) == ("MAL-1", "critical", True)


def test_advisory_text_is_sanitised() -> None:
    (advisory,) = advisories_for(_JINJA, [_record("GHSA-1", summary="::error::x\u202e\x1b[31m")])
    assert "\x1b" not in advisory.summary
    assert "\u202e" not in advisory.summary
    assert not advisory.summary.startswith("::")


def test_reader_blocks_symlinks_traversal_and_huge_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (tmp_path / "outside").write_text("secret")
    (repo / "uv.lock").symlink_to(tmp_path / "outside")
    (repo / "go.mod").write_text("module x")
    reader = LockfileReader(str(repo))
    assert reader("go.mod") == "module x"
    for path in ("uv.lock", "../outside"):
        with pytest.raises(ValueError, match=r"Symlink|outside"):
            reader(path)
    monkeypatch.setattr("spectra.infrastructure.lockfile_reader._MAX_BYTES", 3)
    with pytest.raises(OSError, match="larger"):
        reader("go.mod")


def test_reader_refuses_a_named_pipe_and_drops_a_byte_order_mark(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "uv.lock")
    (tmp_path / "go.mod").write_bytes(b"\xef\xbb\xbfmodule x")
    reader = LockfileReader(str(tmp_path))
    with pytest.raises(OSError, match="not a regular file"):
        reader("uv.lock")
    assert reader("go.mod") == "module x"
