"""``spectra ai-lint`` use case: find where untrusted text can steer an AI agent in CI.

Layer 2 — pure functions over :class:`AgentFileBundle`; no I/O, never
executes anything it reads. The infrastructure source adapter reads and
parses files; this module only applies rules.

Fail-closed contract: an in-scope file the adapter could not analyse
(symlink out of the repo, oversized, binary, invalid or duplicate-key
YAML) becomes an ``ai-lint-unreadable`` finding, never a silent pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from spectra.entities.ai_lint import (
    AgentFile,
    AgentFileBundle,
    AgentScanFinding,
    AgentScanReport,
    ScanNode,
)
from spectra.entities.models import compute_finding_signature
from spectra.use_cases import ai_lint_rules as rules
from spectra.use_cases.ai_lint_text import find_hidden_chars, sanitize_untrusted
from spectra.use_cases.ai_lint_yaml import (
    AI_SECRET,
    child,
    entry,
    is_ai_step,
    is_self_gated,
    local_target,
    scalars,
    steps_of,
    text_of,
)
from spectra.use_cases.interfaces import AgentFileSourcePort

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from spectra.entities.models import AnalysisReport, Waiver

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
_PRIVILEGED = frozenset({"pull_request_target", "workflow_run"})
_UNTRUSTED_TEXT = frozenset(
    {
        "issues",
        "issue_comment",
        "pull_request_review",
        "pull_request_review_comment",
        "discussion",
        "discussion_comment",
    }
)
# Triggers whose event payload has no attacker-written issue/PR/comment text.
_NO_EVENT_TEXT = frozenset({"schedule", "workflow_dispatch"})
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# github['event']['issue']['body'] is the same value as github.event.issue.body.
_BRACKET_ACCESS = re.compile(r"\[\s*['\"]([\w-]+)['\"]\s*\]")
_MAX_REUSABLE_DEPTH = 3
_UNTRUSTED_CONTEXT = re.compile(
    r"github\.head_ref"
    r"|toJSON\(\s*github(?:\.event(?:\.(?:issue|comment|pull_request(?:\.head)?|review|discussion"
    r"|head_commit|commits|changes|pages|workflow_run|client_payload))?)?\s*\)"
    r"|github\.event\.[\w.\[\]'\"*-]*?\b(?:title|body|message|head_ref|head_branch|label)\b"
    r"|github\.event\.[\w.\[\]'\"*-]*?\bhead\.ref\b",
    re.IGNORECASE,  # GitHub ignores case in function and context names
)
# These calls and comparisons return a boolean, so the text they read never
# reaches the output: ``contains(github.event.comment.body, '@bot')``.
_EVENT_PATH = r"github\.event\.[\w.*-]+"
_BOOLEAN_TEST = re.compile(
    rf"\b(?:contains|startsWith|endsWith)\(\s*{_EVENT_PATH}\s*,\s*'[^']*'\s*\)"
    rf"|{_EVENT_PATH}\s*[!=]=\s*'[^']*'(?!')",
    re.IGNORECASE,
)
_HEAD_REF = re.compile(
    r"pull_request\.head\.|github\.head_ref|refs/pull/|\bpull/[^/\n]+/(?:head|merge)\b"
    r"|workflow_run\.head_|\bgh\s+pr\s+checkout\b"
)
_UPSTREAM_PUSH = re.compile(r"\(*\s*github\.event\.workflow_run\.event\s*==\s*'push'\s*\)*")
_WHOLE_EXPRESSION = re.compile(r"\$\{\{((?:(?!\}\}).)*)\}\}", re.DOTALL)
_ACTOR = r"(?:github\.(?:triggering_)?actor|github\.event\.sender\.login)\b"
_ASSOCIATION = r"github\.event\.[\w.]*author_association\b"
_TRUSTED = r"['\"](?:OWNER|MEMBER|COLLABORATOR)['\"]"
# A mention is not a check: ``github.actor == github.event.issue.user.login``
# is true for everyone. The other side must be a fixed name or a trusted role.
_FIXED_NAME = r"(?:'[^']+'|\b(?:vars|env|secrets|needs|github)\.(?!event|actor|triggering_actor)[\w.-]+)"
_ACTOR_GATE = re.compile(
    rf"{_ACTOR}\s*==\s*{_FIXED_NAME}|{_FIXED_NAME}\s*==\s*{_ACTOR}"
    rf"|(?<!!)\bcontains\(\s*(?!github\.event)(?:fromJSON\([^()]*\)|[^,()]+)\s*,\s*{_ACTOR}"
    rf"|{_ASSOCIATION}\s*==\s*{_TRUSTED}|{_TRUSTED}\s*==\s*{_ASSOCIATION}"
    rf"|(?<!!)\bcontains\(\s*fromJSON\(\s*'\[\s*{_TRUSTED}(?:\s*,\s*{_TRUSTED})*\s*\]'\s*\)\s*,\s*{_ASSOCIATION}"
    rf"|(?<!!)\bcontains\(\s*'[\s,]*(?:(?:OWNER|MEMBER|COLLABORATOR)[\s,]*)+'\s*,\s*{_ASSOCIATION}"
)
# Excluding one actor (usually a bot) still lets every other user through.
_ACTOR_EXCLUSION = re.compile(
    r"(?:github\.(?:triggering_)?actor|sender\.login)\s*!=\s*'[^']*'"
    r"|!\s*(?:contains|startsWith|endsWith)\(\s*github\.(?:triggering_)?actor\s*,\s*'[^']*'\s*\)"
)
# Text with balanced parentheses. The patterns below read this many levels.
_MAX_NESTING = 4
_LEVEL_1 = r"(?:[^()]|\([^()]*\))*"
_LEVEL_2 = rf"(?:[^()]|\({_LEVEL_1}\))*"
_BALANCED = rf"(?:[^()]|\({_LEVEL_2}\))*"
_NEGATED_GROUP = re.compile(rf"!\s*\({_BALANCED}\)")
_PLAIN_GROUP = re.compile(rf"(?<!\w)\(({_BALANCED})\)")
_AI_WORKFLOW_NAME = re.compile(r"(?<![a-z])ai(?![a-z])|claude|codex|gemini|gpt|llm|copilot|review", re.IGNORECASE)
_WILDCARD_KEYS = frozenset({"allowed_non_write_users", "allow-users", "allowed_bots", "allow_users"})


@dataclass(frozen=True)
class _StepScope:
    """What the step rules need besides the steps themselves."""

    path: str
    actions: Mapping[str, AgentFile]
    job_env: ScanNode | None = None
    event_text_possible: bool = True
    keyed: bool = False


@dataclass(frozen=True)
class _Context:
    """Per-file inputs shared by the workflow rules."""

    path: str
    triggers: frozenset[str]
    trigger_line: int
    workflow_env: ScanNode | None
    actions: Mapping[str, AgentFile]
    workflows: Mapping[str, AgentFile]


def lint_repository(source: AgentFileSourcePort, root: str) -> AgentScanReport:
    """Collect in-scope files under ``root`` through ``source`` and scan them."""
    return scan_agent_files(source.collect(root))


def scan_agent_files(bundle: AgentFileBundle) -> AgentScanReport:
    """Apply every rule to ``bundle`` and return findings sorted by severity."""
    index = {f.path: f for f in bundle.files if f.kind != "instructions"}
    found: dict[tuple[str, int, str], AgentScanFinding] = {}
    for agent_file in bundle.files:
        for item in _scan_file(agent_file, index):
            found.setdefault((item.waiver_signature, item.line, item.evidence), item)
    ordered = sorted(found.values(), key=lambda f: (_SEVERITY_ORDER[f.severity], f.file_path, f.line, f.rule_id))
    unanalysed = tuple(sanitize_untrusted(label, limit=300) for label in bundle.unanalysed)
    return AgentScanReport(findings=tuple(ordered), files_scanned=len(bundle.files), unanalysed=unanalysed)


def attach_ai_lint(report: AnalysisReport, scan: AgentScanReport, waivers: tuple[Waiver, ...]) -> AnalysisReport:
    """Return ``report`` carrying ``scan``, minus findings a signed waiver covers.

    The scan goes in its own field: ``findings`` and ``score_card`` are untouched.
    Inline pragmas are ignored, because the PR under review could add one.
    """
    waived = {w.finding_signature for w in waivers}
    kept = tuple(f for f in scan.findings if f.waiver_signature not in waived)
    section = scan.model_copy(update={"findings": kept, "waived_count": len(scan.findings) - len(kept)})
    return report.model_copy(update={"ai_lint": section})


def _scan_file(agent_file: AgentFile, index: Mapping[str, AgentFile]) -> list[AgentScanFinding]:
    if agent_file.problem:
        return [_finding(rules.UNREADABLE, (agent_file.path, 1), agent_file.problem)]
    found = _hidden_unicode(agent_file)
    if agent_file.tree is None:
        return found
    if agent_file.kind == "workflow":
        found.extend(_scan_workflow(agent_file, index))
    elif agent_file.kind == "action":
        scope = _StepScope(path=agent_file.path, actions=index)
        found.extend(_scan_steps(scope, steps_of(agent_file.tree)))
    return found


def _finding(rule: rules.Rule, where: tuple[str, int], evidence: str) -> AgentScanFinding:
    path, line = where
    return AgentScanFinding(
        rule_id=rule.rule_id,
        severity=rule.severity,
        title=rule.title,
        file_path=sanitize_untrusted(path, limit=300),
        line=max(line, 1),
        evidence=sanitize_untrusted(evidence),
        recommendation=rule.recommendation,
        reference=rule.reference,
        waiver_signature=compute_finding_signature(path, rule.rule_id, rule.severity),
    )


def _hidden_unicode(agent_file: AgentFile) -> list[AgentScanFinding]:
    hit = find_hidden_chars(agent_file.text)
    if hit is None:
        return []
    evidence = f"{hit.count} hidden character(s); first is {hit.label} U+{hit.codepoint:04X}"
    return [_finding(rules.HIDDEN_UNICODE, (agent_file.path, hit.line), evidence)]


# ── Workflows ─────────────────────────────────────────────────


def _scan_workflow(agent_file: AgentFile, index: Mapping[str, AgentFile]) -> list[AgentScanFinding]:
    tree = agent_file.tree
    on_entry = entry(tree, "on")
    ctx = _Context(
        path=agent_file.path,
        triggers=_triggers(on_entry.value if on_entry else None),
        trigger_line=on_entry.line if on_entry else 1,
        workflow_env=child(tree, "env"),
        actions={k: v for k, v in index.items() if v.kind == "action"},
        workflows={k: v for k, v in index.items() if v.kind == "workflow"},
    )
    jobs = child(tree, "jobs")
    found: list[AgentScanFinding] = []
    for job in jobs.entries if jobs is not None and jobs.kind == "map" else ():
        found.extend(_scan_job(ctx, job.value, job.line))
    return found


def _triggers(node: ScanNode | None) -> frozenset[str]:
    if node is None:
        return frozenset()
    if node.kind == "scalar":
        return frozenset({node.scalar})
    if node.kind == "seq":
        return frozenset(item.scalar for item in node.items if item.kind == "scalar")
    return frozenset(e.key for e in node.entries)


def _scan_job(ctx: _Context, job: ScanNode, line: int) -> list[AgentScanFinding]:
    found = _unverified_reusable(ctx.path, job, line)
    steps = steps_of(job)
    ai_steps = [s for s in steps if is_ai_step(s, ctx.actions)]
    event_text = not ctx.triggers or not ctx.triggers <= _NO_EVENT_TEXT
    keyed = _holds_ai_key(child(job, "env"), ctx.workflow_env) and any(text_of(s, "run") for s in steps)
    scope = _StepScope(ctx.path, ctx.actions, child(job, "env"), event_text, keyed)
    found.extend(_scan_steps(scope, steps))
    if not keyed and not ai_steps and not _local_reusable_is_ai(ctx, text_of(job, "uses"), frozenset()):
        return found
    found.extend(_trigger_findings(ctx, job, ai_steps))
    if event_text:
        # Covers the workflow env and the inputs a reusable AI workflow receives.
        found.extend(_env_text_findings(ctx.path, (ctx.workflow_env, child(job, "with"))))
    return found


def _holds_ai_key(*envs: ScanNode | None) -> bool:
    """True when a job or workflow env hands a model key to every step."""
    return any(AI_SECRET.search(value.scalar) for env in envs for value in scalars(env))


def _local_reusable_is_ai(ctx: _Context, uses: str, seen: frozenset[str]) -> bool:
    """True when a local reusable workflow reaches an AI step, following nested calls."""
    path = local_target(uses).split("@")[0]
    target = ctx.workflows.get(path)
    if target is None or target.tree is None or path in seen or len(seen) >= _MAX_REUSABLE_DEPTH:
        return False
    jobs = child(target.tree, "jobs")
    job_nodes = [j.value for j in jobs.entries] if jobs is not None and jobs.kind == "map" else []
    nested = seen | {path}
    return any(
        any(is_ai_step(s, ctx.actions) for s in steps_of(job))
        or _local_reusable_is_ai(ctx, text_of(job, "uses"), nested)
        for job in job_nodes
    )


def _scan_steps(scope: _StepScope, steps: tuple[ScanNode, ...]) -> list[AgentScanFinding]:
    ai_steps = [s for s in steps if is_ai_step(s, scope.actions)]
    # Any command in a job that holds a model key may start an agent.
    prompted = [s for s in steps if s in ai_steps or (scope.keyed and text_of(s, "run"))]
    found: list[AgentScanFinding] = []
    for step in prompted if scope.event_text_possible else ():
        found.extend(_event_text_in_step(scope.path, step))
        found.extend(_wildcard_users(scope.path, step))
    if prompted and scope.event_text_possible:
        found.extend(_env_text_findings(scope.path, (scope.job_env,)))
    found.extend(_ai_output_to_shell(scope.path, steps, ai_steps))
    return found


def _trigger_findings(ctx: _Context, job: ScanNode, ai_steps: list[ScanNode]) -> list[AgentScanFinding]:
    privileged = sorted(ctx.triggers & _PRIVILEGED)
    if privileged == ["workflow_run"] and _requires_upstream_push(job):
        return []
    if privileged:
        checkout = _head_checkout_line(steps_of(job))
        if checkout and not text_of(job, "environment") and child(job, "environment") is None:
            return [_finding(rules.PR_HEAD_CHECKOUT, (ctx.path, checkout), f"on: {', '.join(privileged)}")]
        return [_finding(rules.PRIVILEGED_TRIGGER, (ctx.path, ctx.trigger_line), f"on: {', '.join(privileged)}")]
    untrusted = sorted(ctx.triggers & _UNTRUSTED_TEXT)
    if untrusted and not _is_actor_gated(job, ai_steps):
        return [_finding(rules.UNGATED_COMMENT_TRIGGER, (ctx.path, ctx.trigger_line), f"on: {', '.join(untrusted)}")]
    return []


def _requires_upstream_push(job: ScanNode) -> bool:
    """True when the job's ``if`` only lets push-triggered runs through.

    A fork cannot push to this repository, so such a job is out of its reach.
    Only a plain ``a && b`` chain with the push test as one whole part counts.
    Anything else could be true for other events, so it keeps the finding.
    """
    condition = text_of(job, "if").strip()
    whole = _WHOLE_EXPRESSION.fullmatch(condition)
    parts = [part.strip() for part in (whole[1] if whole else condition).split("&&")]
    if "||" in condition or any(part.count("(") != part.count(")") for part in parts):
        return False
    return any(_UPSTREAM_PUSH.fullmatch(part) for part in parts)


def _head_checkout_line(steps: tuple[ScanNode, ...]) -> int:
    for step in steps:
        uses = text_of(step, "uses").lower()
        ref = text_of(child(step, "with"), "ref")
        if uses.startswith("actions/checkout") and _HEAD_REF.search(ref):
            return step.line
        if _HEAD_REF.search(text_of(step, "run")) and "checkout" in text_of(step, "run"):
            return step.line
    return 0


def _is_actor_gated(job: ScanNode, ai_steps: list[ScanNode]) -> bool:
    """A job-level check covers every step; otherwise every AI step needs its own.

    An action that checks write access itself counts as gated.
    """
    if _has_actor_check(job):
        return True
    return bool(ai_steps) and all(is_self_gated(s) or _has_actor_check(s) for s in ai_steps)


def _has_actor_check(node: ScanNode) -> bool:
    condition = text_of(node, "if")
    if _nesting(condition) > _MAX_NESTING:
        return False  # too deep to read, so it does not count as a check
    condition = _NEGATED_GROUP.sub("", condition)
    while condition != (plain := _PLAIN_GROUP.sub(r"\1", condition)):
        condition = plain
    return _ACTOR_GATE.search(_ACTOR_EXCLUSION.sub("", condition)) is not None


def _nesting(text: str) -> int:
    """Return how many parentheses are open at the deepest point."""
    depth = deepest = 0
    for char in text:
        depth += (char == "(") - (char == ")")
        deepest = max(deepest, depth)
    return deepest


def _expressions(text: str) -> list[str]:
    """Return ``${{ }}`` bodies with bracket property access rewritten as dots."""
    return [_BRACKET_ACCESS.sub(r".\1", expr) for expr in _EXPRESSION.findall(text)]


def _untrusted_hits(nodes: Iterable[ScanNode]) -> list[ScanNode]:
    return [n for n in nodes if any(_emits_untrusted(e) for e in _expressions(n.scalar))]


def _emits_untrusted(expression: str) -> bool:
    return _UNTRUSTED_CONTEXT.search(_BOOLEAN_TEST.sub("", expression)) is not None


def _event_text_in_step(path: str, step: ScanNode) -> list[AgentScanFinding]:
    nodes = [*scalars(child(step, "with")), *scalars(child(step, "env"))]
    run = child(step, "run")
    if run is not None:
        nodes.append(run)
    return [_finding(rules.EVENT_TEXT_IN_PROMPT, (path, n.line), n.scalar) for n in _untrusted_hits(nodes)]


def _env_text_findings(path: str, envs: tuple[ScanNode | None, ...]) -> list[AgentScanFinding]:
    nodes = [n for env in envs for n in scalars(env)]
    return [_finding(rules.EVENT_TEXT_IN_PROMPT, (path, n.line), n.scalar) for n in _untrusted_hits(nodes)]


def _wildcard_users(path: str, step: ScanNode) -> list[AgentScanFinding]:
    with_node = child(step, "with")
    pairs = with_node.entries if with_node is not None else ()
    return [
        _finding(rules.WILDCARD_USERS, (path, p.line), f"{p.key}: {p.value.scalar}")
        for p in pairs
        if p.key in _WILDCARD_KEYS and p.value.scalar.strip().strip("'\"") == "*"
    ]


def _ai_output_to_shell(path: str, steps: tuple[ScanNode, ...], ai_steps: list[ScanNode]) -> list[AgentScanFinding]:
    ids = {text_of(s, "id") for s in ai_steps} - {""}
    if not ids:
        return []
    pattern = re.compile(r"steps\.(?:" + "|".join(re.escape(i) for i in sorted(ids)) + r")\.outputs")
    found: list[AgentScanFinding] = []
    for step in steps:
        run = child(step, "run")
        if run is not None and any(pattern.search(e) for e in _expressions(run.scalar)):
            found.append(_finding(rules.AI_OUTPUT_TO_SHELL, (path, run.line), run.scalar))
    return found


def _unverified_reusable(path: str, job: ScanNode, line: int) -> list[AgentScanFinding]:
    uses = text_of(job, "uses")
    if not uses or local_target(uses):
        return []
    secrets = child(job, "secrets")
    inherits = secrets is not None and secrets.kind == "scalar" and secrets.scalar == "inherit"
    passes_ai_key = any(AI_SECRET.search(s.scalar) for s in scalars(secrets))
    looks_ai = _AI_WORKFLOW_NAME.search(uses.split("@")[0].rsplit("/", 1)[-1]) is not None
    if passes_ai_key or (inherits and looks_ai):
        return [_finding(rules.UNVERIFIED_REUSABLE, (path, line), f"uses: {uses}")]
    return []


__all__ = ["attach_ai_lint", "lint_repository", "scan_agent_files"]
