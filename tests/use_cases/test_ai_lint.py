"""Rule tests for ``spectra ai-lint`` (use-case layer).

Workflow fixtures are inline strings parsed with the real YAML parser so
line numbers match what users see. Nothing is written at a path an agent
would load.
"""

from __future__ import annotations

from textwrap import dedent

import pytest

from spectra.entities.ai_lint import AgentFile, AgentFileBundle
from spectra.infrastructure.ai_lint_source import parse_yaml_tree
from spectra.use_cases.ai_lint import scan_agent_files
from spectra.use_cases.ai_lint_rules import ALL_RULES


def _wf(text: str, path: str = ".github/workflows/ai.yml", kind: str = "workflow") -> AgentFile:
    body = dedent(text)
    return AgentFile(path=path, kind=kind, text=body, tree=parse_yaml_tree(body))  # type: ignore[arg-type]


def _rules(*files: AgentFile) -> list[str]:
    report = scan_agent_files(AgentFileBundle(files=files))
    return [f.rule_id for f in report.findings]


CLAUDE_STEP = """
      - uses: anthropics/claude-code-action@v1
        with:
          anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}
"""


def test_pull_request_target_with_ai_step_is_privileged_trigger() -> None:
    wf = _wf("on: pull_request_target\njobs:\n  review:\n    runs-on: ubuntu-latest\n    steps:" + CLAUDE_STEP)
    assert _rules(wf) == ["ai-workflow-privileged-trigger"]


def test_pr_head_checkout_under_pull_request_target_is_critical() -> None:
    wf = _wf(
        """
        on: [pull_request_target]
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - uses: actions/checkout@v4
                with:
                  ref: ${{ github.event.pull_request.head.sha }}
              - run: npx -y @anthropic-ai/claude-code -p "review"
        """
    )
    report = scan_agent_files(AgentFileBundle(files=(wf,)))
    assert report.findings[0].rule_id == "ai-workflow-pr-head-checkout"
    assert report.findings[0].severity == "critical"
    assert report.findings[0].line == 7


def test_pull_request_trigger_without_secrets_misuse_is_clean() -> None:
    wf = _wf("on: pull_request\njobs:\n  review:\n    runs-on: ubuntu-latest\n    steps:" + CLAUDE_STEP)
    assert _rules(wf) == []


def test_non_ai_workflow_on_pull_request_target_is_out_of_scope() -> None:
    wf = _wf(
        """
        on: pull_request_target
        jobs:
          label:
            runs-on: ubuntu-latest
            steps:
              - uses: actions/labeler@v5
        """
    )
    assert _rules(wf) == []


def test_event_body_interpolated_into_prompt() -> None:
    wf = _wf(
        """
        on: issues
        jobs:
          triage:
            if: github.event.issue.author_association == 'OWNER'
            runs-on: ubuntu-latest
            steps:
              - uses: google-github-actions/run-gemini-cli@v0
                with:
                  prompt: "Triage this: ${{ github.event.issue.body }}"
                  gemini_api_key: ${{ secrets.GEMINI_API_KEY }}
        """
    )
    assert _rules(wf) == ["ai-workflow-event-text-in-prompt"]


def test_event_text_via_env_indirection_is_caught() -> None:
    wf = _wf(
        """
        on: issue_comment
        jobs:
          triage:
            runs-on: ubuntu-latest
            env:
              TITLE: ${{ github.event.issue.title }}
            steps:
              - run: claude --model x -p "Summarise $TITLE"
                env:
                  ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
        """
    )
    assert sorted(_rules(wf)) == ["ai-workflow-event-text-in-prompt", "ai-workflow-ungated-comment-trigger"]


def test_comment_trigger_with_actor_gate_is_clean() -> None:
    prefix = dedent(
        """
        on: issue_comment
        jobs:
          respond:
            if: contains(fromJSON('["OWNER","MEMBER"]'), github.event.comment.author_association)
            runs-on: ubuntu-latest
            steps:"""
    )
    wf = _wf(prefix + CLAUDE_STEP)
    assert _rules(wf) == []


def test_wildcard_users_allowlist() -> None:
    wf = _wf(
        """
        on: pull_request
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - uses: anthropics/claude-code-action@v1
                with:
                  allowed_non_write_users: "*"
        """
    )
    assert _rules(wf) == ["ai-workflow-wildcard-users"]


def test_ai_output_interpolated_into_shell() -> None:
    wf = _wf(
        """
        on: pull_request
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - id: ai
                uses: actions/ai-inference@v1
                with:
                  prompt: summarise
              - run: echo "${{ steps.ai.outputs.response }}" >> notes.md
        """
    )
    assert _rules(wf) == ["ai-workflow-ai-output-to-shell"]


def test_unknown_action_with_ai_secret_counts_as_ai_step() -> None:
    wf = _wf(
        """
        on: pull_request_target
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - uses: someone/new-ai-reviewer@v2
                with:
                  key: ${{ secrets.OPENAI_API_KEY }}
        """
    )
    assert _rules(wf) == ["ai-workflow-privileged-trigger"]


def test_local_composite_action_is_resolved() -> None:
    action = _wf(
        """
        runs:
          using: composite
          steps:
            - run: codex exec "review the diff"
              shell: bash
        """,
        path=".github/actions/review/action.yml",
        kind="action",
    )
    wf = _wf(
        """
        on: pull_request_target
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - uses: ./.github/actions/review
        """
    )
    assert _rules(wf, action) == ["ai-workflow-privileged-trigger"]


def test_local_reusable_workflow_is_resolved() -> None:
    callee = _wf(
        "on: workflow_call\njobs:\n  r:\n    runs-on: ubuntu-latest\n    steps:" + CLAUDE_STEP,
        path=".github/workflows/review.yml",
    )
    caller = _wf(
        """
        on: pull_request_target
        jobs:
          call:
            uses: ./.github/workflows/review.yml
        """,
        path=".github/workflows/caller.yml",
    )
    assert _rules(caller, callee) == ["ai-workflow-privileged-trigger"]


def test_remote_reusable_workflow_with_inherited_secrets() -> None:
    wf = _wf(
        """
        on: pull_request
        jobs:
          call:
            uses: org/shared/.github/workflows/ai.yml@main
            secrets: inherit
        """
    )
    assert _rules(wf) == ["ai-workflow-unverified-reusable"]


@pytest.mark.parametrize(
    ("char", "expected"),
    [
        ("\u200b", True),
        ("\u202e", True),
        ("\U000e0049", True),
        ("\u200d", False),  # ZWJ in emoji / Indic text is benign
        ("\u200e", False),  # LRM in RTL prose is benign
    ],
)
def test_hidden_unicode_in_agent_instructions(char: str, expected: bool) -> None:
    md = AgentFile(path="AGENTS.md", kind="instructions", text=f"# Rules\nBe nice.{char} ok\n")
    assert (_rules(md) == ["agent-files-hidden-unicode"]) is expected


def test_bom_at_offset_zero_and_subdivision_flag_are_ignored() -> None:
    flag = "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"
    md = AgentFile(path="CLAUDE.md", kind="instructions", text=f"\ufeff# Team {flag}\n")
    assert _rules(md) == []


def test_unreadable_file_fails_closed() -> None:
    bad = AgentFile(path=".github/workflows/x.yml", kind="workflow", problem="larger than 1048576 bytes")
    report = scan_agent_files(AgentFileBundle(files=(bad,)))
    assert [(f.rule_id, f.severity) for f in report.findings] == [("ai-lint-unreadable", "high")]


def test_evidence_is_sanitised() -> None:
    wf = _wf(
        """
        on: pull_request
        jobs:
          review:
            runs-on: ubuntu-latest
            steps:
              - uses: anthropics/claude-code-action@v1
                with:
                  prompt: "::add-mask::x ${{ github.event.pull_request.title }}"
        """
    )
    evidence = scan_agent_files(AgentFileBundle(files=(wf,))).findings[0].evidence
    assert not evidence.startswith("::")


def test_findings_sorted_by_severity_and_unanalysed_passed_through() -> None:
    low = _wf("on: pull_request\njobs:\n  c:\n    uses: o/r/.github/workflows/ai-review.yml@v1\n    secrets: inherit\n")
    high = AgentFile(path="AGENTS.md", kind="instructions", text="x\u202ey")
    report = scan_agent_files(AgentFileBundle(files=(low, high), unanalysed=(".mcp.json",)))
    assert [f.severity for f in report.findings] == ["high", "low"]
    assert report.unanalysed == (".mcp.json",)
    assert report.files_scanned == 2


def test_rule_ids_match_inline_pragma_regex() -> None:
    import re

    for rule in ALL_RULES:
        assert re.fullmatch(r"[A-Za-z0-9_\-]+", rule.rule_id), rule.rule_id


def test_github_pat_named_after_a_provider_is_not_an_ai_key() -> None:
    wf = _wf(
        """
        on: pull_request_target
        jobs:
          notes:
            runs-on: ubuntu-latest
            steps:
              - run: gh release view
                env:
                  GH_TOKEN: ${{ secrets.GEMINI_CLI_ROBOT_GITHUB_PAT }}
        """
    )
    assert _rules(wf) == []


def test_environment_gate_downgrades_head_checkout_to_privileged_trigger() -> None:
    wf = _wf(
        """
        on: pull_request_target
        jobs:
          evals:
            environment: eval-gate
            runs-on: ubuntu-latest
            steps:
              - uses: actions/checkout@v4
                with:
                  ref: ${{ github.event.pull_request.head.sha }}
              - run: npm run evals
                env:
                  GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
        """
    )
    assert _rules(wf) == ["ai-workflow-privileged-trigger"]


def test_inherited_secrets_to_non_ai_reusable_workflow_is_clean() -> None:
    wf = _wf(
        """
        on: push
        jobs:
          build:
            uses: org/shared/.github/workflows/build-binaries.yml@v1
            secrets: inherit
        """
    )
    assert _rules(wf) == []


def test_same_finding_in_many_jobs_is_reported_once() -> None:
    job = "  j{n}:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: openai/codex-action@v1\n"
    wf = _wf("on: workflow_run\njobs:\n" + "".join(job.format(n=n) for n in range(4)))
    assert _rules(wf) == ["ai-workflow-privileged-trigger"]


def test_event_text_on_schedule_only_workflow_is_not_flagged() -> None:
    wf = _wf(
        """
        on:
          schedule:
            - cron: '0 * * * *'
          workflow_dispatch:
        jobs:
          dedup:
            runs-on: ubuntu-latest
            steps:
              - uses: google-github-actions/run-gemini-cli@v0
                env:
                  ISSUE_TITLE: ${{ github.event.issue.title }}
        """
    )
    assert _rules(wf) == []
