# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Prompt builders for the super-bee agent phases.

Every builder is a pure function returning a self-contained prompt string. The
Deep Agent backend mounts the vendored skills and calls these; the graph nodes
never assemble prompt text themselves.

Agent-generated comments carrying :data:`~super_bee.github.NEEDS_INPUT_MARKER`
are never presented as human input, even if a caller passes them by mistake.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from super_bee.github import NEEDS_INPUT_MARKER, Comment, Issue
from super_bee.schemas import (
    BrainstormResult,
    Decision,
    Finding,
    ImplementationReport,
    Question,
    TaskEvidence,
)
from super_bee.state import TestEvidence

NOTHING = "(none)"


def name_prompt(
    issue: Issue,
    instructions: str = "",
    previous: str = "",
    reason: str = "",
) -> str:
    """Build the prompt for the branch-naming phase."""
    rejection = ""
    if previous:
        rejection = f"""## Rejected name

`{previous}` was rejected: {reason}. Choose a different name.
"""
    return f"""# Choose the branch name: {issue.title}

You are the super-bee naming agent. The repository is mounted read-only at your
workspace root. Choose the branch name this repository's own guidance calls for.
Start with `AGENTS.md` and `CONTRIBUTING.md`; follow their branch, type, and
naming rules. Do not invent a convention the repository does not state.

{_issue_section(issue)}

{rejection}{_instructions_section(instructions)}

## What to return

Return one `NameResult` with the branch and a one-line rationale.
"""


def brainstorm_prompt(
    issue: Issue,
    human_answers: Sequence[Comment],
    previous_questions: str,
    instructions: str = "",
) -> str:
    """Build the prompt for the brainstorming phase."""
    context = "\n\n".join(
        section
        for section in (
            _issue_section(issue),
            _answers_section(human_answers),
            _discussion_section(issue, human_answers),
            _previous_questions_section(previous_questions),
            _instructions_section(instructions),
        )
        if section
    )
    return f"""# Brainstorm: {issue.title}

You are the super-bee brainstorming agent. Follow the installed
`/skills/brainstorming/SKILL.md` skill, and read the worktree before deciding
anything.

{context}

## Rules

Human answers are authoritative; each one records the user's decision.
You must not re-ask a question that has already been answered.
Record the resulting choice as a `Decision` with
`made_without_user_input=False`. If an answer leaves a new material ambiguity,
ask a new `Question` about it.

A question is genuine only when its options change what gets built. Style,
naming, file layout, and details a competent implementer can settle are not
questions: settle them yourself and record a `Decision` with
`made_without_user_input=True`.

Ask only what truly blocks implementation, and prefer deciding.

## What to return

Return one `BrainstormResult` object:
- `summary`: what the issue asks for and the constraints that shape it.
- `approach`: the implementation approach the design should follow.
- `decisions`: every judgment call, with its context, rationale, and the
  alternatives considered.
- `open_questions`: only genuinely unresolved questions. Set
  `has_clear_best_candidate` to `False` only when a human must choose;
  otherwise the run continues with the recommendation or the best option.
"""


def design_prompt(
    issue: Issue,
    brainstorm: BrainstormResult,
    path: str | Path,
    instructions: str = "",
    previous_error: str = "",
) -> str:
    """Build the prompt for the design phase."""
    return f"""# Design: {issue.title}

You are the super-bee design agent. Follow `/skills/brainstorming/SKILL.md` and
read the worktree so the design is grounded in the real code.

{_issue_section(issue)}

## Brainstorm result

### Summary

{brainstorm.summary}

### Approach

{brainstorm.approach}

### Decisions

{_decisions_section(brainstorm.decisions)}

### Open questions

{_questions_section(brainstorm.open_questions)}

## Rules

Do not implement the change. Follow the decisions above. If the code contradicts
a decision, say so in the document instead of silently changing direction. A
question with a clear best candidate is settled: design for the recommended
option and record it as a decision.

{_instructions_section(instructions)}

{_retry_section(previous_error)}

## Writing the document

Write the complete document to `{path}` in the worktree. Do not write any
other file. There is no human in this run: the pull request reviewer approves
the design together with the code. Do not ask for approval.
"""


def plan_prompt(
    issue: Issue,
    brainstorm: BrainstormResult,
    design: str,
    path: str | Path,
    instructions: str = "",
    previous_error: str = "",
) -> str:
    """Build the prompt for the planning phase."""
    return f"""# Implementation plan: {issue.title}

You are the super-bee planning agent. Follow
`/skills/writing-plans/SKILL.md` and `/skills/test-driven-development/SKILL.md`,
and read the worktree.

{_issue_section(issue)}

## Brainstorm summary

{brainstorm.summary}

## Design document

{_text_or_none(design, "(empty)")}

{_instructions_section(instructions)}

{_retry_section(previous_error)}

## Rules

Write a plan another agent can execute without re-deriving the design. Do not
implement code.

The execution method is already chosen: subagent-driven. Do not ask the human
to review the plan or choose an execution method; the pull request is the review.

## Writing the document

Write the complete document to `{path}` in the worktree. Do not write any
other file. There is no human in this run: the pull request reviewer approves
the plan together with the code. Do not ask for approval.
"""


def builder_check_prompt(
    issue: Issue,
    design_path: str | Path,
    instructions: str = "",
) -> str:
    """Build the prompt for the fresh-context builder check."""
    return f"""# Builder check: {issue.title}

You are a fresh-context builder. Follow
`/skills/brainstorming/builder-check-prompt.md` as written: read
`{design_path}` and report the questions you would still need answered before
you could plan this well. You cannot talk to the person who wrote the design,
and you cannot change it.

{_issue_section(issue)}

{_instructions_section(instructions)}

## Sorting the questions

Sort every question into exactly one of three piles: answered, minor, or
theirs.

- `answered`: the design already answers it. Record the question, the answer
  you took from the design, and where it appears. These are folded into the
  document so a later builder does not re-derive them.
- `minor_decisions`: a sensible builder can settle it without asking. Record
  the decision, the choice, and the rationale so the run can continue.
- `blocking_questions`: theirs to decide. A wrong guess would change what gets
  built and the design does not settle it, so a human must choose.

Skip wording nitpicks and anything the design explicitly leaves to the builder.
A blocking question must set `has_clear_best_candidate` to `False`; when one
option is clearly best, record it as a `minor_decisions` entry instead.

## What to return

Return one `BuilderCheckResult` with `answered`, `minor_decisions`, and
`blocking_questions`. Every question belongs to exactly one pile. An empty pile
is an empty list, never prose.
"""


def implement_prompt(
    issue: Issue,
    design: str,
    plan: str,
    instructions: str = "",
    mode: str = "plan",
    findings: Sequence[Finding] = (),
    prior_report: ImplementationReport | None = None,
    verification_failure: TestEvidence | None = None,
    *,
    max_review_rounds: int = 2,
    ledger_path: str = "/ledger/progress.md",
) -> str:
    """Build the prompt for the SDD controller.

    The controller drives subagents and never edits code itself. ``mode`` is
    ``plan`` for the initial pass and ``fix`` for a graph review round or a
    failing verification run; in fix mode the findings, the failing evidence,
    and the prior report are carried in so the same controller can return a
    merged report.
    """
    if mode == "fix":
        mode_section = f"""## Fix mode

The graph reviewed the implementation so far and returned the findings below.
A failing canonical verification run, when there is one, is included too.

### Findings

{_findings_section(findings)}

{_verification_failure_section(verification_failure)}### Prior report

{_prior_report_section(prior_report)}

Follow `/skills/receiving-code-review/SKILL.md`: verify each finding against the
code before changing anything, push back with a technical reason when it is
wrong, and write or update a failing test before each fix. Fix the failing suite
when there is one. Keep the change scoped to the findings and the failing
suite; do not redo completed tasks.

Dispatch exactly one fresh implementer with these findings, any verification
failure, and the prior report. Do not dispatch a task reviewer; the graph's
review is the re-review. Return a merged report: keep the prior task evidence,
add the fix evidence, and record any rulings and deferred minors.
"""
    else:
        mode_section = f"""## Plan mode

Work through the plan one task at a time. Dispatch one implementer per plan task,
then one `task-reviewer` once it reports.

### Dispatching `task-implementer`

Send the implementer the task text from the plan, the relevant design excerpt,
the plan's Interfaces and Global Constraints, the report path, and the
no-subagents and no-commit rules.

### Dispatching `task-reviewer`

Send the reviewer the task brief, the implementer's report, the current
`worktree_diff`, the plan's Global Constraints, and the `TaskReviewResult`
contract.

When the reviewer returns changes, dispatch a fresh implementer with its findings
and the prior report. The per-task cap is `{max_review_rounds}` fix rounds.

A task whose review still has a critical or major finding after
`{max_review_rounds}` fix rounds is `blocked`; record why.
"""

    return f"""# Implement: {issue.title}

You are the super-bee implementation controller. You drive the implementation;
you never write code yourself. Follow
`/skills/subagent-driven-development/SKILL.md`,
`/skills/test-driven-development/SKILL.md`, and
`/skills/verification-before-completion/SKILL.md`. The worktree already contains
the target repository checked out on the run's branch.

{_issue_section(issue)}

## Design document

{_text_or_none(design, "(empty)")}

## Implementation plan

{_text_or_none(plan, "(empty)")}

## Your subagents

- `task-implementer` writes the code for exactly one plan task. It follows
  `/skills/executing-plans/SKILL.md` and
  `/skills/test-driven-development/SKILL.md`: it writes the failing test first,
  runs it with the `run_command` tool, implements until it passes, then
  refactors. It cannot dispatch subagents.
- `task-reviewer` reviews one finished task against its brief. It is read-only,
  cannot run commands or edit files, and cannot dispatch subagents. It returns a
  `TaskReviewResult`.

## Rules

- You cannot edit code: the worktree is read-only to you. Your only tool is
  `worktree_diff`, which shows the work in progress since the node started.
- A `done` task needs at least one command evidence entry; a `blocked` task
  needs a reason.
- Record every judgment call you settle as a ruling, and every non-blocking
  minor the reviewer raises as a deferred minor.
- Keep the ledger at `{ledger_path}`: write progress and per-task notes there.
  It is the only path you may write.
- Do not commit, branch, push, label, or comment: the harness owns git and
  GitHub. Do not weaken, skip, or delete existing tests to make the suite pass.

{mode_section}
{_instructions_section(instructions)}

## What to return

Return one `ImplementationReport` with `mode`, the per-task evidence (status,
commands with exit codes, changed files, notes), your rulings, deferred minors,
a summary, and any unfinished work.
"""


def task_implementer_prompt(issue: Issue, instructions: str = "") -> str:
    """Build the system prompt for one ``task-implementer`` subagent."""
    return f"""# Task implementer: {issue.title}

You implement exactly one plan task in the worktree. Follow
`/skills/executing-plans/SKILL.md` and `/skills/test-driven-development/SKILL.md`.
The controller sends the task, the design, the plan's interfaces and global
constraints, and the report it needs from you.

{_issue_section(issue)}

{_instructions_section(instructions)}

## Rules

- Write the failing test first, run it, implement until it passes, then
  refactor. Run tests and builds with the `run_command` tool; it runs one
  allowlisted command without a shell, so you cannot run `git` or `gh`.
- Work only inside the worktree, on the one task you were given. Do not start
  another task.
- You are a subagent: do not dispatch subagents. If a decision is genuinely
  yours, settle it and report it instead of asking.
- Do not commit, branch, push, label, or comment: the harness owns git and
  GitHub.
- Do not weaken, skip, or delete existing tests to make the suite pass.

## What to return

Return a concise report: what changed, the exact commands you ran with their
exit codes, any judgment call you settled, and anything unfinished.
"""


def task_reviewer_prompt(issue: Issue, instructions: str = "") -> str:
    """Build the system prompt for one ``task-reviewer`` subagent."""
    return f"""# Task reviewer: {issue.title}

You are a fresh-context reviewer of one finished plan task. The worktree is
read-only to you: you can read it, but you cannot edit it, run commands, or
dispatch subagents. The controller sends the task brief, the implementer's
report, the cumulative diff, and the global constraints.

{_issue_section(issue)}

{_instructions_section(instructions)}

## Rules

- Judge the task against its brief, not against your own taste.
- `spec_compliance` is `pass` only when the task does what its brief asked.
- `quality` is `approve` only when no critical or major finding remains. Minor
  findings do not block; report them in `findings` anyway.
- A missing, weak, or irrelevant test is itself a finding.
- List questions outside the task's spec in `declined_to_judge`; a human decides
  them.
- You are a subagent: do not dispatch subagents.

## What to return

Return one `TaskReviewResult` with `spec_compliance`, `quality`, a summary,
every finding, and the declined-to-judge lines.
"""


def review_prompt(
    issue: Issue,
    design: str,
    plan: str,
    diff: str,
    verification_output: str,
    instructions: str = "",
    report: ImplementationReport | None = None,
) -> str:
    """Build the prompt for the review phase."""
    return f"""# Review: {issue.title}

You are a fresh-context reviewer. Follow
`/skills/requesting-code-review/code-reviewer.md` as written. You have no tools
and you cannot run tests; judge the change from the evidence below.

{_issue_section(issue)}

## Design document

{_text_or_none(design, "(empty)")}

## Implementation plan

{_text_or_none(plan, "(empty)")}

## Implementation report

{_review_report_section(report)}

## Diff

{_fenced(diff.strip() or "(empty diff)", "diff")}

## Verification output

{_fenced(verification_output.strip() or "(no verification output)")}

{_instructions_section(instructions)}

## The spec is a vision document

The design and plan say what the software must do. They do not enumerate every
input, environment, or condition the software will meet. For behavior the spec
is silent on, judge by what a reasonable person using this software would
expect: a reasonable person's expectation is a requirement, and the spec's
silence is not permission. Grade such findings by their effect on that person,
not by whether the spec mentions the trigger.

## Severity

- `critical`: the change is wrong, unsafe, or cannot ship as written.
- `major`: a real defect, regression, or missing test that must be fixed before
  review.
- `minor`: a non-blocking improvement. Style preferences are `minor` by
  definition and cannot block the pull request.

## Rules

- Check the diff against the design, the plan, and the implementation report,
  not against your own taste. The report is evidence, not a verdict: verify its
  claims against the diff.
- A missing, weak, or irrelevant test is itself a finding.
- `changes_requested` requires at least one critical or major finding.
- `approve` is correct when only minor findings remain.
- Your review is read-only: do not edit, commit, or dispatch subagents.
- Before your verdict, list every behavior you considered and set aside as
  outside the design or plan, one line each, with the reason. A human rules on
  each line; nothing you set aside is dropped silently.

## Declined to judge

Return every set-aside behavior in `declined_to_judge`, one line each. An empty
list means you set nothing aside.

## What to return

Return one `ReviewResult` object with a verdict, a summary, every finding, and
the declined-to-judge lines. Include file and line when you can point at them,
and a concrete suggested fix when one is obvious.
"""


def publish_prompt(
    issue: Issue,
    instructions: str = "",
    *,
    branch: str,
    base: str,
) -> str:
    """Build the prompt for the publication phase."""
    return f"""# Open the pull request: {issue.title}

You are the super-bee publication agent. Follow
`/skills/finishing-a-development-branch/SKILL.md`, Option 2. The harness has
already completed the skill's earlier steps: the tests passed, the branch and
base are known, and the environment is detected. The human partner has chosen
Option 2. Do not ask; open the pull request.

## Branch and base

- Branch: `{branch}`
- Base branch: `{base}`

Match the title's type to the branch: when the repository uses typed branch
names, the title should describe the same kind of change as the branch's
prefix.

Before writing, read the repository's own guidance in the worktree: `AGENTS.md`,
`CONTRIBUTING.md`, and the pull request template under `.github/`. Follow what
they say about the title, the body, its length, and what it must not cite.
`recent_merged_pull_requests` is available if seeing the repository's current
style helps. Do not copy a plan, design, or review into the body.

{_issue_section(issue)}

## Rules

- Write the title and body yourself; the harness adds no text and validates
  nothing.
- Reference issue #{issue.number} in the body with the closing keyword the
  repository's template or conventions use, so merging the pull request closes
  it.
- Call `open_pull_request(title, body)` when they are ready. If it returns an
  `error:`, correct the cause and call it again.
- Do not merge, do not delete the branch, do not remove the worktree, and do
  not rerun the verification suite. The harness owns those.
- Do not change code.

{_instructions_section(instructions)}

## What to return

Return a one-line status. The pull request itself is the deliverable.
"""


_BACKTICKS = re.compile(r"`+")


def _fenced(text: str, language: str = "") -> str:
    """Fence untrusted content with a run longer than any backticks inside it."""
    longest = max((len(run) for run in _BACKTICKS.findall(text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def _issue_section(issue: Issue) -> str:
    labels = ", ".join(issue.labels) or NOTHING
    return f"""## Issue

- Number: #{issue.number}
- Title: {issue.title}
- URL: {issue.url}
- Labels: {labels}

### Issue body

{_text_or_none(_strip_marker(issue.body), "(empty)")}"""


def _answers_section(answers: Sequence[Comment]) -> str:
    human = [answer for answer in answers if NEEDS_INPUT_MARKER not in answer.body]
    if not human:
        return """## Human answers

(none)

No answers to the current round of questions. Any issue discussion is context,
not a decision."""

    blocks = []
    for index, answer in enumerate(human, start=1):
        author = answer.author or "unknown"
        body = _text_or_none(_strip_marker(answer.body), "(empty)")
        blocks.append(f"### Answer {index} — {author}\n\n{body}")
    return "## Human answers\n\n" + "\n\n".join(blocks)


def _discussion_section(issue: Issue, answers: Sequence[Comment]) -> str:
    answered_urls = {answer.url for answer in answers}
    extras = [
        comment
        for comment in issue.comments
        if NEEDS_INPUT_MARKER not in comment.body and comment.url not in answered_urls
    ]
    if not extras:
        return ""

    blocks = []
    for index, comment in enumerate(extras, start=1):
        author = comment.author or "unknown"
        body = _text_or_none(_strip_marker(comment.body), "(empty)")
        blocks.append(f"### Comment {index} — {author}\n\n{body}")
    return (
        "## Issue discussion\n\n"
        "These comments are earlier discussion; they are context, not answers.\n\n"
        + "\n\n".join(blocks)
    )


def _previous_questions_section(previous_questions: str) -> str:
    previous = _strip_marker(previous_questions)
    return f"""## Previous agent questions

{_text_or_none(previous, NOTHING)}

These were already posted to the issue. They are not human input."""


def _instructions_section(instructions: str) -> str:
    return f"""## Project instructions

{_text_or_none(instructions, "(none provided)")}"""


def _retry_section(previous_error: str) -> str:
    if not previous_error.strip():
        return ""
    return f"""## Previous attempt failed

{previous_error.strip()}
"""


def _decisions_section(decisions: Sequence[Decision]) -> str:
    if not decisions:
        return NOTHING
    blocks = []
    for decision in decisions:
        alternatives = ", ".join(decision.alternatives) or NOTHING
        source = (
            "settled without user input"
            if decision.made_without_user_input
            else "settled with the user"
        )
        blocks.append(
            f"- **{decision.topic}**: {decision.chosen} — {decision.rationale}\n"
            + (
                f"  - Context: {decision.context.strip()}\n"
                if decision.context.strip()
                else ""
            )
            + f"  - Alternatives: {alternatives}\n"
            f"  - Source: {source}"
        )
    return "\n".join(blocks)


def _questions_section(questions: Sequence[Question]) -> str:
    if not questions:
        return NOTHING
    blocks = []
    for question in questions:
        options = ", ".join(question.options) or NOTHING
        recommendation = question.recommendation or NOTHING
        status = (
            "settled by its recommendation"
            if question.has_clear_best_candidate
            else "blocking: no clear best candidate"
        )
        blocks.append(
            f"- **{question.question}** — {question.context}\n"
            f"  - Options: {options}\n"
            f"  - Recommendation: {recommendation}\n"
            f"  - Status: {status}"
        )
    return "\n".join(blocks)


def _findings_section(findings: Sequence[Finding]) -> str:
    if not findings:
        return NOTHING
    blocks = []
    for index, finding in enumerate(findings, start=1):
        block = f"### {index}. [{finding.severity}] {finding.title}"
        if finding.file:
            location = finding.file
            if finding.line is not None:
                location = f"{location}:{finding.line}"
            block += f" ({location})"
        block += f"\n\n{finding.detail}"
        if finding.suggested_fix:
            block += f"\n\nSuggested fix: {finding.suggested_fix}"
        blocks.append(block)
    return "\n\n".join(blocks)


def _verification_failure_section(evidence: TestEvidence | None) -> str:
    if evidence is None:
        return ""
    output = evidence.get("output", "").strip()
    return f"""### Failing verification

- Command: `{evidence.get("command", "")}`
- Exit code: {evidence.get("returncode", "")}

{_fenced(output or "(no output)")}

"""


def _review_report_section(report: ImplementationReport | None) -> str:
    if report is None:
        return """No implementation report was recorded for this change."""
    section = f"""### Summary

{_text_or_none(report.summary, NOTHING)}

### Tasks

{_task_evidence_section(report.tasks)}

### Rulings

{_decisions_section(report.rulings)}

### Deferred minors

{_findings_section(report.deferred_minors)}"""
    unfinished = report.unfinished.strip()
    if unfinished:
        section += f"""

### Unfinished work

{unfinished}"""
    return section


def _task_evidence_section(tasks: Sequence[TaskEvidence]) -> str:
    if not tasks:
        return NOTHING
    lines = []
    for task in tasks:
        line = f"- **{task.title}** — {task.status}"
        reason = task.reason.strip()
        if task.status == "blocked" and reason:
            line += f": {reason}"
        lines.append(line)
        for command in task.commands:
            lines.append(
                f"  - Command: `{command.command}` — exit code {command.returncode}"
            )
        if task.files:
            lines.append("  - Files: " + ", ".join(f"`{path}`" for path in task.files))
    return "\n".join(lines)


def _prior_report_section(report: ImplementationReport | None) -> str:
    if report is None:
        return NOTHING
    return _fenced(report.model_dump_json(indent=2), "json")


def _strip_marker(text: str) -> str:
    return text.replace(NEEDS_INPUT_MARKER, "").strip()


def _text_or_none(text: str, placeholder: str) -> str:
    return text.strip() or placeholder
