"""Run ``scripts/trusted-policy.js`` (used by action.yml) against a fake GitHub API."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "trusted-policy.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")

HARNESS = """
const run = require(process.argv[1]);
const { files, branchError, contentStatus } = JSON.parse(process.argv[2]);
const out = { outputs: {}, warnings: [], refs: [] };
const fail = (status) => { throw Object.assign(new Error('api'), { status }); };
const github = { rest: { repos: {
  getBranch: async ({ branch }) => branchError ? fail(branchError) : { data: { commit: { sha: `sha-of-${branch}` } } },
  getContent: async ({ path, ref }) => {
    out.refs.push(ref);
    if (contentStatus) fail(contentStatus);
    return path in files ? { data: files[path] } : fail(404);
  },
} } };
const context = {
  repo: { owner: 'acme', repo: 'app' },
  payload: { pull_request: { base: { ref: 'main' }, head: { repo: { full_name: 'fork/app' } } } },
};
const core = { info() {}, warning: (m) => out.warnings.push(m), setOutput: (k, v) => { out.outputs[k] = v; } };
run({ github, context, core }).then(() => console.log(JSON.stringify(out)));
"""


def _checkout(root: Path, origin: str = "https://github.com/acme/app") -> Path:
    repo = root / "work"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S603, S607
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", origin], check=True)  # noqa: S603, S607
    return repo


def _run(repo: Path, target: str = ".", **api: object) -> subprocess.CompletedProcess[str]:
    temp = repo.parent / "temp"
    temp.mkdir(exist_ok=True)
    env = {**os.environ, "TARGET": target, "GITHUB_WORKSPACE": str(repo), "RUNNER_TEMP": str(temp)}
    args = [str(NODE), "-e", HARNESS, str(SCRIPT), json.dumps({"files": {}, **api})]
    return subprocess.run(args, cwd=repo, env=env, capture_output=True, text=True, timeout=30, check=False)  # noqa: S603


def _result(done: subprocess.CompletedProcess[str]) -> dict:
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_base_branch_policy_replaces_the_pull_request_copy(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    (repo / ".spectra-policy.yml").write_text("severity_gate: none\n", encoding="utf-8")
    result = _result(_run(repo, files={".spectra-policy.yml": "severity_gate: high\n"}))
    saved = Path(result["outputs"]["policy"])
    assert saved.read_text(encoding="utf-8") == "severity_gate: high\n"
    assert repo not in saved.parents
    assert set(result["refs"]) == {"sha-of-main"}
    assert len(result["warnings"]) == 1


def test_files_missing_on_the_base_branch_become_empty_copies(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    (repo / ".spectra-approvers.yml").write_text("approvers: []\n", encoding="utf-8")
    result = _result(_run(repo))
    assert Path(result["outputs"]["approvers"]).read_text(encoding="utf-8") == ""
    assert Path(result["outputs"]["policy"]).read_text(encoding="utf-8") == ""


def test_a_subdirectory_uses_its_own_policy(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    (repo / "services" / "api").mkdir(parents=True)
    result = _result(_run(repo, "services/api", files={"services/api/.spectra-policy.yml": "a: 1\n"}))
    assert Path(result["outputs"]["policy"]).read_text(encoding="utf-8") == "a: 1\n"


@pytest.mark.parametrize("prefix", ["", "file://"])
@pytest.mark.parametrize("root", ["~/work", "{repo}"])
def test_every_way_to_write_a_local_path_uses_the_base_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prefix: str, root: str
) -> None:
    repo = _checkout(tmp_path)
    (repo / "pkg").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    target = f"{prefix}{root.format(repo=repo)}/pkg"
    result = _result(_run(repo, target, files={"pkg/.spectra-policy.yml": "a: 1\n"}))
    assert Path(result["outputs"]["policy"]).read_text(encoding="utf-8") == "a: 1\n"


@pytest.mark.parametrize("target", ["", "missing", "file://missing", "~someone/app", "FILE:///tmp"])
def test_a_path_that_cannot_be_read_fails_the_step(tmp_path: Path, target: str) -> None:
    assert _run(_checkout(tmp_path), target).returncode != 0


def test_a_fork_checkout_still_uses_the_base_branch(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, "https://github.com/Fork/app.git")
    assert "policy" in _result(_run(repo))["outputs"]


@pytest.mark.parametrize("target", [".", "https://github.com/other/tool"])
def test_another_repository_keeps_its_own_policy(tmp_path: Path, target: str) -> None:
    repo = _checkout(tmp_path, "https://github.com/other/tool")
    assert _result(_run(repo, target))["outputs"] == {}


@pytest.mark.parametrize("api", [{"branchError": 404}, {"branchError": 403}, {"contentStatus": 500}])
def test_an_api_error_fails_the_step(tmp_path: Path, api: dict[str, int]) -> None:
    assert _run(_checkout(tmp_path), **api).returncode != 0


def test_a_planted_bare_repository_does_not_pass_for_another_one(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    subprocess.run(["git", "init", "-q", "--bare", str(repo / "pkg")], check=True)  # noqa: S603, S607
    planted = ["git", "-C", str(repo / "pkg"), "remote", "add", "origin", "https://github.com/other/tool"]
    subprocess.run(planted, check=True)  # noqa: S603
    result = _result(_run(repo, "pkg", files={"pkg/.spectra-policy.yml": "a: 1\n"}))
    assert Path(result["outputs"]["policy"]).read_text(encoding="utf-8") == "a: 1\n"


def test_a_submodule_does_not_bring_its_own_policy(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    (repo / "pkg").mkdir()
    (tmp_path / "inner").mkdir()
    other = _checkout(tmp_path / "inner", "https://github.com/other/tool")
    (repo / "pkg" / ".git").write_text(f"gitdir: {other / '.git'}\n", encoding="utf-8")
    result = _result(_run(repo, "pkg", files={"pkg/.spectra-policy.yml": "a: 1\n"}))
    assert Path(result["outputs"]["policy"]).read_text(encoding="utf-8") == "a: 1\n"


@pytest.mark.parametrize("target", ["pkg", "pkg/sub"])
def test_a_linked_folder_fails_the_step(tmp_path: Path, target: str) -> None:
    repo = _checkout(tmp_path)
    (repo / "elsewhere" / "sub").mkdir(parents=True)
    (repo / "pkg").symlink_to("elsewhere")
    assert _run(repo, target).returncode != 0


def test_another_checkout_beside_the_repository_keeps_its_own_policy(tmp_path: Path) -> None:
    repo = _checkout(tmp_path)
    (tmp_path / "inner").mkdir()
    shutil.move(_checkout(tmp_path / "inner", "https://github.com/other/tool"), repo / "tool")
    assert _result(_run(repo, "tool"))["outputs"] == {}
