"""Files a scanned repository controls are read once, bounded, and checked."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from spectra.entities.errors import AgentError
from spectra.infrastructure.ai_lint_source import FileAgentSource
from spectra.infrastructure.config_reader import parse_config_yaml, read_repo_text
from spectra.infrastructure.git_adapter import GitAdapter
from spectra.infrastructure.ingest_adrs import scan_adrs
from spectra.infrastructure.regex_secret_scanner import RegexSecretScanner
from spectra.infrastructure.yaml_policy_adapter import YamlPolicyAdapter

_TOKEN = "ghp_" + "a1B2" * 9


class TestSourceReads:
    async def test_password_added_to_an_env_file_is_not_read(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("DB_PASSWORD=ordinarypassword123")
        with pytest.raises(ValueError, match="after the secret scan"):
            await GitAdapter(refuse_secrets=True).read_file(str(tmp_path), ".env")

    def test_folder_swapped_for_a_link_does_not_lead_out(self, tmp_path: Path) -> None:
        for name in ("repo", "outside"):
            (tmp_path / name).mkdir()
        (tmp_path / "outside" / "a.py").write_text("private")
        (tmp_path / "repo" / "src").symlink_to(tmp_path / "outside")
        with pytest.raises(OSError):
            read_repo_text(tmp_path / "repo", Path("src/a.py"))

    def test_credential_in_a_name_is_hidden_in_every_finding(self, tmp_path: Path) -> None:
        name = f"{_TOKEN}.txt"
        (tmp_path / name).write_text(f"KEY = '{_TOKEN}'")
        findings = RegexSecretScanner().scan(str(tmp_path), [name])
        assert len(findings) == 2
        assert not any(_TOKEN in f.file_path for f in findings)

    async def test_secret_added_after_the_scan_is_not_read(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        (tmp_path / "a.py").write_text(f"KEY = '{_TOKEN}'")
        with pytest.raises(ValueError, match="after the secret scan"):
            await GitAdapter(refuse_secrets=True).read_file(str(tmp_path), "a.py")
        assert "a.py" in caplog.text
        assert _TOKEN not in caplog.text

    async def test_allow_secrets_still_reads(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text(_TOKEN)
        assert await GitAdapter().read_file(str(tmp_path), "a.py") == _TOKEN

    async def test_git_folder_is_not_read(self, tmp_path: Path) -> None:
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "config").write_text("x")
        with pytest.raises(ValueError, match="Git's own files"):
            await GitAdapter().read_file(str(tmp_path), ".git/config")

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
    async def test_named_pipe_is_refused_at_once(self, tmp_path: Path) -> None:
        os.mkfifo(tmp_path / "pipe.py")
        with pytest.raises(OSError, match="not a regular file"):
            await GitAdapter().read_file(str(tmp_path), "pipe.py")


class TestSecretScan:
    def test_secret_in_a_file_name_is_found_and_not_shown(self, tmp_path: Path) -> None:
        name = f"notes-{_TOKEN}.txt"
        (tmp_path / name).write_text("")
        (finding,) = RegexSecretScanner().scan(str(tmp_path), [name])
        assert finding.pattern_name == "github_pat"
        assert _TOKEN not in finding.file_path

    @pytest.mark.parametrize("line", ["export DB_PASS=abcdefgh12345", "DB_PASS = abcdefgh12345"])
    def test_other_dotenv_forms(self, tmp_path: Path, line: str) -> None:
        (tmp_path / ".env").write_text(line)
        assert [f.pattern_name for f in RegexSecretScanner().scan(str(tmp_path), [".env"])] == ["dotenv_value"]


class TestConfigYaml:
    @pytest.mark.parametrize("text", ["a: 1\na: 2", "x:\n  - {b: 1, b: 2}"])
    def test_repeated_key_is_refused(self, text: str) -> None:
        with pytest.raises(yaml.YAMLError, match="given twice"):
            parse_config_yaml(text)

    def test_anchors_and_merges_still_work(self) -> None:
        parsed = parse_config_yaml("base: &b {k: 1}\none:\n  <<: *b\n  j: 2\ntwo: *b")
        assert parsed == {"base": {"k": 1}, "one": {"k": 1, "j": 2}, "two": {"k": 1}}

    @pytest.mark.parametrize("text", ["severity_gate: critical\nseverity_gate: none", "version: 2"])
    def test_policy_that_would_lose_its_gate_is_refused(self, tmp_path: Path, text: str) -> None:
        (tmp_path / "policy.yml").write_text(text)
        with pytest.raises(AgentError, match="SPEC-012"):
            YamlPolicyAdapter().load(tmp_path / "policy.yml")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_named_pipe_among_the_adrs_does_not_block(tmp_path: Path) -> None:
    folder = tmp_path / "docs" / "architecture" / "adr"
    folder.mkdir(parents=True)
    os.mkfifo(folder / "0001-block.md")
    (folder / "0002-fine.md").write_text("# Fine")
    events = scan_adrs(workspace=tmp_path, repo_url="r", actor="a")
    assert [e.payload["title"] for e in events] == ["Fine"]


class TestAiLintSource:
    def test_link_loop_is_a_finding_not_a_crash(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").symlink_to("AGENTS.md")
        (file,) = FileAgentSource().collect(str(tmp_path)).files
        assert "symlink" in file.problem

    def test_links_to_one_large_file_hit_a_total_limit(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").write_text("x" * 1_000_000)
        for i in range(40):
            (tmp_path / f"pkg{i}").mkdir()
            (tmp_path / f"pkg{i}" / "AGENTS.md").symlink_to(tmp_path / "AGENTS.md")
        files = FileAgentSource().collect(str(tmp_path)).files
        assert len(files) == 41
        assert any("too large in total" in f.problem for f in files)
