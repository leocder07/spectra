"""Tests for the GitHub composite Action manifest (``action.yml``).

These checks lock in the wire format the Action presents to consumers
so a YAML refactor (e.g. reordering keys) cannot accidentally drop the
``fail-on`` input or stop forwarding it to the CLI.

The tests parse ``action.yml`` with ``yaml.safe_load`` rather than
shelling out to ``yq`` so they run anywhere ``pyyaml`` is installed
(every dev environment ships it transitively via Anthropic SDK).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTION_YML = REPO_ROOT / "action.yml"


@pytest.fixture(scope="module")
def action_manifest() -> dict:
    """Parse action.yml once per test module."""
    raw = ACTION_YML.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict), "action.yml must parse to a mapping"
    return parsed


def _run_step_script(manifest: dict) -> str:
    """Return the bash script of the 'Run Spectra' composite step."""
    steps = manifest["runs"]["steps"]
    for step in steps:
        if step.get("id") == "run":
            return step["run"]
    pytest.fail("'Run Spectra' step (id=run) not found in action.yml")


# ── Q2 #19: fail-on input ────────────────────────────────────


class TestFailOnActionInput:
    def test_inputs_block_declares_fail_on(self, action_manifest):
        assert "fail-on" in action_manifest["inputs"]

    def test_fail_on_default_is_critical(self, action_manifest):
        # Action default: protect main from critical findings out of the box.
        # Distinct from the CLI default (none) so existing local scripts
        # don't silently start failing.
        assert action_manifest["inputs"]["fail-on"]["default"] == "critical"

    def test_fail_on_is_optional(self, action_manifest):
        # required: false (or omitted) so consumers can rely on the default.
        assert action_manifest["inputs"]["fail-on"].get("required", False) is False

    def test_fail_on_has_one_line_description(self, action_manifest):
        desc = action_manifest["inputs"]["fail-on"]["description"]
        assert isinstance(desc, str)
        assert desc.strip()
        # One-line guidance — prefer concise over multi-line YAML literals.
        assert "\n" not in desc.strip()

    def test_fail_on_description_lists_choices(self, action_manifest):
        desc = action_manifest["inputs"]["fail-on"]["description"].lower()
        # All five accepted values must be discoverable from the input doc
        # (CRITICAL is the load-bearing one for CI).
        for value in ("critical", "high", "medium", "low", "none"):
            assert value in desc, (
                f"--fail-on description must mention {value!r} so consumers "
                "can discover all allowed values from the marketplace UI"
            )

    def test_run_step_forwards_fail_on_to_cli(self, action_manifest):
        # The composite step must pass --fail-on so the CLI severity gate
        # actually fires; without this line the input is dead weight.
        script = _run_step_script(action_manifest)
        assert '--fail-on "${FAIL_ON}"' in script
        assert _step(action_manifest, "Run Spectra")["env"]["FAIL_ON"] == "${{ inputs.fail-on }}"


# ── Smoke checks (anti-regression for the rest of the inputs) ─


class TestActionManifestSmoke:
    def test_existing_inputs_still_present(self, action_manifest):
        # If anyone refactors and accidentally drops a public input, this
        # catches the contract break before users see it.
        inputs = action_manifest["inputs"]
        for required_input in (
            "anthropic-api-key",
            "path",
            "format",
            "quick-mode",
            "comment-on-pr",
            "python-version",
            "spectra-version",
        ):
            assert required_input in inputs, f"Public input {required_input!r} must remain in action.yml"

    def test_run_step_invokes_spectra_analyze(self, action_manifest):
        script = _run_step_script(action_manifest)
        assert "spectra analyze" in script


def test_manifest_text_holds_no_expressions(action_manifest):
    # GitHub evaluates expressions everywhere in the manifest. `secrets` in an
    # input description made the runner refuse to load the Action at all.
    for name, spec in {**action_manifest["inputs"], **action_manifest["outputs"]}.items():
        assert "${{" not in spec["description"], name
    assert "secrets." not in str(action_manifest)


# ── Keyless mode ─────────────────────────────────────────────

RISKY_WORKFLOW = """
on: pull_request_target
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: google-github-actions/run-gemini-cli@v0
"""


def _step(manifest: dict, name: str) -> dict:
    return next(s for s in manifest["runs"]["steps"] if s.get("name") == name)


def _run_script(script: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run a step the way the runner does, with this checkout's CLI on PATH."""
    bash = shutil.which("bash")
    assert bash is not None
    bin_dir = cwd.parent / "bin"
    bin_dir.mkdir(exist_ok=True)
    launcher = bin_dir / "spectra"
    launcher.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -c "from spectra.infrastructure.main import cli; cli()" "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    full_env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "GITHUB_OUTPUT": str(cwd.parent / "output"),
        **env,
    }
    command = [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c", script]
    return subprocess.run(command, cwd=cwd, env=full_env, capture_output=True, text=True, check=False)  # noqa: S603


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root


def _add_workflow(root: Path) -> None:
    target = root / ".github" / "workflows" / "ai.yml"
    target.parent.mkdir(parents=True)
    target.write_text(RISKY_WORKFLOW, encoding="utf-8")


class TestAiLintMode:
    def test_analyze_stays_the_default_and_key_is_optional(self, action_manifest):
        assert action_manifest["inputs"]["mode"]["default"] == "analyze"
        assert action_manifest["inputs"]["anthropic-api-key"]["required"] is False

    def test_no_step_that_runs_in_ai_lint_mode_sees_the_key(self, action_manifest):
        for step in action_manifest["runs"]["steps"]:
            if "anthropic-api-key" in str(step):
                assert "inputs.mode == 'analyze'" in step["if"]

    def test_keyless_steps_never_interpolate_inputs_into_the_script(self, action_manifest):
        for name in ("Check mode", "Run ai-lint", "Enforce ai-lint gate"):
            assert "${{" not in _step(action_manifest, name)["run"]

    def test_setup_python_does_not_need_a_python_project(self, action_manifest):
        assert "cache" not in _step(action_manifest, "Set up Python")["with"]

    @pytest.mark.parametrize(("mode", "code"), [("analyze", 0), ("ai-lint", 0), ("ailint", 2), ("", 2)])
    def test_unknown_mode_fails(self, action_manifest, workspace, mode, code):
        result = _run_script(_step(action_manifest, "Check mode")["run"], workspace, {"MODE": mode})
        assert result.returncode == code

    @pytest.mark.parametrize(("fail_on", "code"), [("high", "1"), ("critical", "0"), ("none", "0")])
    def test_gate_code_and_report_are_recorded(self, action_manifest, workspace, fail_on, code):
        _add_workflow(workspace)
        env = {"TARGET": ".", "FORMAT": "sarif", "FAIL_ON": fail_on}
        result = _run_script(_step(action_manifest, "Run ai-lint")["run"], workspace, env)
        assert result.returncode == 0, result.stdout + result.stderr
        assert "ai-workflow-privileged-trigger" in result.stdout
        outputs = (workspace.parent / "output").read_text(encoding="utf-8").splitlines()
        assert outputs == ["report_path=spectra-ai-lint.sarif", f"exit_code={code}"]
        assert (workspace / "spectra-ai-lint.sarif").is_file()

    def test_gate_step_re_raises_the_code(self, action_manifest, workspace):
        script = _step(action_manifest, "Enforce ai-lint gate")["run"]
        assert _run_script(script, workspace, {"CODE": "1", "FAIL_ON": "high"}).returncode == 1
        assert _run_script(script, workspace, {"CODE": "0", "FAIL_ON": "high"}).returncode == 0

    @pytest.mark.parametrize(
        ("target", "output_format"),
        [(".", "json"), ("https://example.com/repo", "json"), (".", "html")],
        ids=["empty-workspace", "url", "html"],
    )
    def test_setup_mistakes_fail_the_step(self, action_manifest, workspace, target, output_format):
        env = {"TARGET": target, "FORMAT": output_format, "FAIL_ON": "none"}
        assert _run_script(_step(action_manifest, "Run ai-lint")["run"], workspace, env).returncode == 2


# ── Signed statement about the report ────────────────────────

ATTEST_STEP = "Sign the report with GitHub"


def test_attest_is_off_by_default(action_manifest):
    # It needs extra permissions, so existing workflows would start to fail.
    assert action_manifest["inputs"]["attest"]["default"] == "false"
    assert "inputs.attest == 'true'" in _step(action_manifest, ATTEST_STEP)["if"]


def test_attest_covers_the_report_of_either_mode(action_manifest):
    subject = _step(action_manifest, ATTEST_STEP)["with"]["subject-path"]
    assert subject == action_manifest["outputs"]["findings-json"]["value"]


def test_report_is_signed_after_it_is_written_and_before_the_gates(action_manifest):
    names = [step["name"] for step in action_manifest["runs"]["steps"]]
    position = names.index(ATTEST_STEP)
    assert max(names.index("Run Spectra"), names.index("Run ai-lint")) < position
    assert position < min(names.index("Enforce gate"), names.index("Enforce ai-lint gate"))


@pytest.mark.parametrize(("attest", "code"), [("true", 0), ("false", 0), ("", 0), ("True", 2), ("yes", 2)])
def test_misspelt_attest_fails_instead_of_skipping_the_signature(action_manifest, workspace, attest, code):
    script = _step(action_manifest, "Check mode")["run"]
    assert _run_script(script, workspace, {"MODE": "analyze", "ATTEST": attest}).returncode == code


def test_third_party_actions_are_pinned_to_a_commit(action_manifest):
    for step in action_manifest["runs"]["steps"]:
        if "uses" in step:
            _, _, ref = step["uses"].partition("@")
            assert len(ref) == 40, step["uses"]


# ── Untrusted checkouts ──────────────────────────────────────


def test_scripts_take_inputs_through_env_only(action_manifest):
    # An expression inside a script is pasted in before bash parses it.
    for step in action_manifest["runs"]["steps"]:
        assert "${{" not in step.get("run", ""), step["name"]


def _parse_outputs(manifest: dict, workspace: Path) -> dict[str, str]:
    output = workspace.parent / "github_output"
    output.write_text("", encoding="utf-8")
    result = _run_script(
        _step(manifest, "Parse grade and score")["run"],
        workspace,
        {"REPORT": "spectra-report-confidential.json", "FORMAT": "json", "GITHUB_OUTPUT": str(output)},
    )
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def test_parse_step_never_imports_code_from_the_repo(action_manifest, tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    (workspace / "json.py").write_text("open('ran', 'w').close()\n", encoding="utf-8")
    report = '{"score_card": {"overall_grade": "B+", "overall_score": 84.5}}'
    (workspace / "spectra-report-confidential.json").write_text(report, encoding="utf-8")
    assert _parse_outputs(action_manifest, workspace) == {"grade": "B+", "score": "84.5"}
    assert not (workspace / "ran").exists()


def test_parse_step_drops_a_grade_that_is_not_a_grade(action_manifest, tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    report = r'{"score_card": {"overall_grade": "A\nscore=100", "overall_score": "1;id"}}'
    (workspace / "spectra-report-confidential.json").write_text(report, encoding="utf-8")
    assert _parse_outputs(action_manifest, workspace) == {"grade": "N/A", "score": "0"}


def test_run_step_discards_a_committed_report(action_manifest, tmp_path):
    workspace = tmp_path / "repo"
    workspace.mkdir()
    planted = workspace / "spectra-report-confidential.json"
    planted.write_text("{}", encoding="utf-8")
    output = tmp_path / "github_output"
    env = {"TARGET": "missing", "EXT": "json", "QUICK_MODE": "false", "FAIL_ON": "critical", "MIN_SCORE": "0"}
    result = _run_script(
        _step(action_manifest, "Run Spectra")["run"],
        workspace,
        {**env, "ANTHROPIC_API_KEY": "", "GITHUB_OUTPUT": str(output)},
    )
    assert result.returncode == 0, result.stderr
    assert "exit_code=0" not in output.read_text(encoding="utf-8")
    assert not planted.exists()


def test_pr_comment_only_reuses_bot_comments(action_manifest):
    script = _step(action_manifest, "Post or update PR comment")["with"]["script"]
    assert "c.user?.type === 'Bot'" in script
