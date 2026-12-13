# PR Comment Output Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Split the single PR evidence comment into verification, review, and
decisions comments, trim verification to the command, render decisions with
context, fix the non-blocking findings rendering, and remove em dashes from
comment templates.

**Architecture:** `publish` builds and posts three comments with distinct
markers, each retried independently. `Decision` gains an optional `context`
field. Everything else is presentation; the graph order and the review gate are
unchanged.

**Tech Stack:** Python 3.12, Pydantic v2, LangGraph, pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-06-pr-comment-output-design.md`

## Global Constraints

- No em dash in any rendered comment template. Model-authored text is not
  rewritten.
- Verification comments show the command and pass/fail only: no output and no
  exit code.
- Decision format threshold: four or fewer decisions render open, five or more
  collapse.
- The pull request is still opened only at `publish`, after review passes.
- `Decision.context` defaults to `""` so existing checkpoints validate.
- Run `uv run ruff format src/super_bee tests` and
  `uv run ruff check src/super_bee tests` before each commit.
- Commit subjects are conventional, lowercase, imperative, and have no footer.

## Review Focus

- A passing verification comment must not leak command output or the exit code.
  Pinned by `test_verification_comment_names_the_command_only`.
- Two minor findings must render as separate list items, not one paragraph.
  Pinned by `test_review_findings_render_as_separate_items`.
- A collapsed summary must escape `<` and `&` so it cannot break the `<details>`
  markup. Pinned by `test_collapsed_decision_escapes_summary_html`.
- A failure posting one comment must still post the others and mark the run
  `partial`. Pinned by `test_publish_marks_partial_when_one_comment_fails`.
- No rendered comment may contain an em dash. Pinned by
  `test_rendered_comments_have_no_em_dash`.

______________________________________________________________________

## Task 1: Add `Decision.context`

**Files:**

- Modify: `src/super_bee/schemas.py:17-33`
- Modify: `src/super_bee/nodes/_common.py:129-142`
- Modify: `src/super_bee/prompts.py:102-112`, `src/super_bee/prompts.py:669-685`
- Test: `tests/test_schemas.py:72-85`, `tests/test_graph.py:92-120`,
  `tests/test_prompts.py`

**Interfaces:**

- Produces: `Decision.context: str` with default `""`.
  `settled_decision(question)` copies `question.context.strip()` into it.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_schemas.py`:

```python
def test_decision_context_defaults_to_empty():
    decision = Decision(topic="t", chosen="c", rationale="r")
    assert decision.context == ""
```

In `tests/test_graph.py`, extend the assertion in
`test_clear_best_questions_become_agent_decisions_on_the_pr` so the settled
decision carries the question's context:

```python
    assert any(
        decision["topic"] == "Which ORM?"
        and decision["chosen"] == "SQLAlchemy"
        and decision["context"] == "Either library works."
        for decision in result["decisions"]
    )
```

Add to `tests/test_prompts.py`:

```python
def test_design_prompt_includes_decision_context():
    brainstorm = _brainstorm().model_copy(
        update={
            "decisions": [
                Decision(
                    topic="database",
                    context="The queue needs a durable store.",
                    chosen="Postgres",
                    rationale="Existing infrastructure.",
                )
            ]
        }
    )
    prompt = design_prompt(_issue(), brainstorm, Path("/w/design.md"))
    assert "The queue needs a durable store." in prompt
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run:
`uv run pytest tests/test_schemas.py::test_decision_context_defaults_to_empty tests/test_graph.py::test_clear_best_questions_become_agent_decisions_on_the_pr tests/test_prompts.py::test_design_prompt_includes_decision_context -v`

Expected: FAIL. The schema test fails on the missing attribute; the graph test
has no `context` key; the prompt test does not find the sentence.

- [ ] **Step 3: Implement**

In `src/super_bee/schemas.py`, add the field after `topic`:

```python
    context: str = Field(
        default="",
        description="What the decision was about and the constraint that forced it.",
    )
```

In `src/super_bee/nodes/_common.py`, add `context=` to the `Decision(...)` in
`settled_decision`:

```python
        context=question.context.strip(),
```

In `src/super_bee/prompts.py`, change the brainstorm contract bullet to:

```text
- `decisions`: every judgment call, with its context, rationale, and the
  alternatives considered.
```

In `_decisions_section`, render the context when present:

```python
        context = decision.context.strip()
        blocks.append(
            f"- **{decision.topic}**: {decision.chosen} — {decision.rationale}\n"
            + (f"  - Context: {context}\n" if context else "")
            + f"  - Alternatives: {alternatives}\n"
            f"  - Source: {source}"
        )
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run:
`uv run pytest tests/test_schemas.py tests/test_graph.py tests/test_prompts.py -q`

Expected: PASS.

- [ ] **Step 5: Format, lint, commit**

```bash
uv run ruff format src/super_bee tests
uv run ruff check src/super_bee tests
git add src/super_bee/schemas.py src/super_bee/nodes/_common.py src/super_bee/prompts.py tests/test_schemas.py tests/test_graph.py tests/test_prompts.py
git commit -m "feat: add context to decisions"
```

______________________________________________________________________

## Task 2: Add verification and review markers

**Files:**

- Modify: `src/super_bee/github.py:24-33`
- Test: `tests/test_github.py:227-235`

**Interfaces:**

- Produces: `VERIFICATION_MARKER = "<!-- super-bee:verification -->"` and
  `REVIEW_MARKER = "<!-- super-bee:review -->"`, both in `AGENT_MARKERS`.

- [ ] **Step 1: Write the failing test**

Import `REVIEW_MARKER` and `VERIFICATION_MARKER` in `tests/test_github.py` and
extend `test_agent_marker_comments_are_never_human_answers`:

```python
def test_agent_marker_comments_are_never_human_answers():
    cs = [
        Comment("bot", f"question {NEEDS_INPUT_MARKER}", "u0", "t0"),
        Comment("a", "Use Postgres", "u1", "t1"),
        Comment("bot", "failed marker <!-- super-bee:failed -->", "u2", "t2"),
        Comment("bot", "partial marker <!-- super-bee:partial -->", "u3", "t3"),
        Comment("bot", f"verification {VERIFICATION_MARKER}", "u4", "t4"),
        Comment("bot", f"review {REVIEW_MARKER}", "u5", "t5"),
        Comment("a", "Also add tests", "u6", "t6"),
    ]
    assert [c.body for c in human_answers(cs)] == ["Use Postgres", "Also add tests"]
```

- [ ] **Step 2: Run the test and confirm it fails**

Run:
`uv run pytest tests/test_github.py::test_agent_marker_comments_are_never_human_answers -v`

Expected: FAIL with an import error for the new names.

- [ ] **Step 3: Implement**

In `src/super_bee/github.py`, add the constants beside the existing ones and
include them in `AGENT_MARKERS`:

```python
VERIFICATION_MARKER = "<!-- super-bee:verification -->"
REVIEW_MARKER = "<!-- super-bee:review -->"
AGENT_MARKERS = (
    NEEDS_INPUT_MARKER,
    DECISIONS_MARKER,
    VERIFICATION_MARKER,
    REVIEW_MARKER,
    FAILED_MARKER,
    PARTIAL_MARKER,
)
```

- [ ] **Step 4: Run the test and confirm it passes**

Run: `uv run pytest tests/test_github.py -q`

Expected: PASS.

- [ ] **Step 5: Format, lint, commit**

```bash
uv run ruff format src/super_bee tests
uv run ruff check src/super_bee tests
git add src/super_bee/github.py tests/test_github.py
git commit -m "feat(github): mark verification and review comments"
```

______________________________________________________________________

## Task 3: Split `publish` into three comments

**Files:**

- Modify: `src/super_bee/nodes/publish.py`
- Modify: `tests/conftest.py:95-105`, `tests/conftest.py:147-155`
- Test: `tests/test_nodes_execution.py:118-131`, `767-945`

**Interfaces:**

- Consumes: `VERIFICATION_MARKER` and `REVIEW_MARKER` from Task 2;
  `Decision.context` from Task 1.

- Produces: `_verification_comment(state) -> str | None`,
  `_review_comment(state) -> str | None`,
  `_decisions_comment(state) -> str | None`, `_finding_item(finding) -> str`.

- [ ] **Step 1: Extend the fake so one marker can fail**

In `tests/conftest.py`, add to `FakeGitHub.__init__`:

```python
        self.fail_pr_markers: set[str] = set()
```

Replace `upsert_pr_comment` with:

```python
    def upsert_pr_comment(self, pr_url: str, body: str, marker: str) -> str:
        self.pr_comment_attempts += 1
        if (
            self.fail_pr_comment
            or self.pr_comment_failures
            or marker in self.fail_pr_markers
        ):
            if self.pr_comment_failures:
                self.pr_comment_failures -= 1
            raise GitHubError("pull request comment failed")
        self.pr_comments.append(body)
        return f"{pr_url}#issuecomment-fake"
```

- [ ] **Step 2: Write the failing tests**

In `tests/test_nodes_execution.py`, import `REVIEW_MARKER` from
`super_bee.github` and add:

```python
def test_publish_posts_three_comments(fakes, state):
    register_worktree(fakes, state)

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "pr"
    assert len(fakes.github.pr_comments) == 3
    verification, review, decisions = fakes.github.pr_comments
    assert "## Verification" in verification
    assert "## Review" in review
    assert "## Decisions made without user input" in decisions


def test_verification_comment_names_the_command_only(fakes, state):
    register_worktree(fakes, state)

    publish_issue(fakes.services, state)

    comment = fakes.github.pr_comments[0]
    assert "✅ `pytest -q` passed" in comment
    assert "1 passed" not in comment
    assert "exit code" not in comment


def test_review_findings_render_as_separate_items(fakes, state):
    register_worktree(fakes, state)
    state["review"] = ReviewResult(
        verdict="approve",
        summary="Sound.",
        findings=[
            Finding(
                severity="minor", title="First", file="a.py", line=1,
                detail="First detail.",
            ),
            Finding(
                severity="minor", title="Second", file="b.py", line=2,
                detail="Second detail.",
            ),
        ],
    ).model_dump()

    publish_issue(fakes.services, state)

    review = fakes.github.pr_comments[1]
    assert "First detail.\n\n- **[minor] Second** (`b.py:2`)" in review


def test_decisions_comment_renders_open_sections(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        {
            "topic": "Disabled-marker reads",
            "context": "The marker doubles as a timestamp.",
            "chosen": "Parse and compare; never write.",
            "rationale": "A write makes every lookup mutate storage.",
            "alternatives": ["Keep the write", "Move cleanup"],
            "made_without_user_input": True,
        }
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "### Disabled-marker reads" in decisions
    assert "The marker doubles as a timestamp." in decisions
    assert (
        "**Decision:** Parse and compare; never write. "
        "A write makes every lookup mutate storage."
    ) in decisions
    assert "**Alternatives considered:**" in decisions
    assert "<details>" not in decisions


def test_publish_marks_partial_when_one_comment_fails(fakes, state):
    register_worktree(fakes, state)
    fakes.github.fail_pr_markers = {REVIEW_MARKER}

    out = publish_issue(fakes.services, state)

    assert out["outcome"] == "partial"
    assert len(fakes.github.pr_comments) == 2
    assert "## Verification" in fakes.github.pr_comments[0]
    assert "## Decisions made without user input" in fakes.github.pr_comments[1]
    assert "evidence comment" in fakes.github.issue_comments[-1].body


def test_rendered_comments_have_no_em_dash(fakes, state):
    register_worktree(fakes, state)
    state["implementation_report"] = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ]
    ).model_dump()
    state["decisions"] = [
        {
            "topic": "Database",
            "chosen": "Postgres",
            "rationale": "Existing store.",
            "alternatives": ["SQLite"],
            "made_without_user_input": True,
            "context": "The queue needs durability.",
        }
    ]

    publish_issue(fakes.services, state)

    for comment in fakes.github.pr_comments:
        assert "—" not in comment
```

Update these existing tests to the new layout:

- `test_publish_posts_evidence_and_keeps_the_record`: assert three comments and
  the three headings instead of one.

- `test_publish_skips_empty_evidence_on_reuse`: unchanged, still asserts no
  comments.

- `test_publish_lists_minor_findings_as_non_blocking`: inspect
  `fakes.github.pr_comments[1]`.

- `test_publish_omits_non_blocking_section_without_minor_findings`: inspect
  `fakes.github.pr_comments[1]`.

- `test_evidence_comment_lists_task_verification`: inspect
  `fakes.github.pr_comments[0]`.

- `test_evidence_comment_lists_unfinished_work`: inspect
  `fakes.github.pr_comments[1]`.

- `test_evidence_comment_lists_deferred_minors_and_declined_lines`: inspect
  `fakes.github.pr_comments[1]`.

- `test_publish_only_logs_decisions_made_without_the_user`: inspect
  `fakes.github.pr_comments[-1]`.

- `test_existing_pr_does_not_push_or_create`: replace the last-comment check
  with `assert any("## Verification" in c for c in fakes.github.pr_comments)`.

- `test_publish_retries_the_evidence_comment`: rename to
  `test_publish_retries_a_failing_comment` and assert `pr_comment_attempts == 5`
  and `len(pr_comments) == 3`.

- `test_publish_notes_a_missing_evidence_comment`: assert
  `pr_comment_attempts == 9` (three comments, three attempts each).

- Delete `test_decisions_table_includes_escaped_alternatives` and
  `test_publish_evidence_fence_survives_backticks_in_output`; Task 4 replaces
  the first and the second has no output to fence.

- [ ] **Step 3: Run the tests and confirm they fail**

Run: `uv run pytest tests/test_nodes_execution.py -q`

Expected: FAIL. `publish` still posts one comment.

- [ ] **Step 4: Implement the renderers and the posting loop**

In `src/super_bee/nodes/publish.py`, update the imports:

```python
from super_bee.github import (
    DECISIONS_MARKER,
    PARTIAL_MARKER,
    REVIEW_MARKER,
    VERIFICATION_MARKER,
)
```

Also remove `import re`, which only the deleted fence helper used.

Replace the single-comment block in `publish_issue` with:

```python
    comments = (
        (_verification_comment, VERIFICATION_MARKER),
        (_review_comment, REVIEW_MARKER),
        (_decisions_comment, DECISIONS_MARKER),
    )
    comment_url = None
    failed = False
    for builder, marker in comments:
        body = builder(state)
        if body is None:
            continue
        url = _post_pr_comment(services, pr_url, body, marker)
        if url is None:
            failed = True
        else:
            comment_url = url
    if failed:
        _note_missing_evidence(services, state)
```

and the return value:

```python
    return {
        "outcome": "partial" if failed else "pr",
        "pr_url": pr_url,
        "comment_url": comment_url,
    }
```

Add:

```python
DECISION_OPEN_LIMIT = 4


def _post_pr_comment(
    services: Services, pr_url: str, body: str, marker: str
) -> str | None:
    for _ in range(_COMMENT_ATTEMPTS):
        try:
            return services.github.upsert_pr_comment(pr_url, body, marker)
        except SuperBeeError:
            continue
    return None


def _verification_comment(state: GraphState) -> str | None:
    evidence = state.get("test_evidence")
    if not evidence:
        return None
    passed = evidence.get("returncode") == 0
    command = _single_line(evidence.get("command", ""))
    lines = [
        "## Verification",
        "",
        f"{'✅' if passed else '❌'} `{command}` {'passed' if passed else 'failed'}",
    ]
    report = _implementation_report(state)
    if report is not None and report.tasks:
        lines += ["", _task_verification_section(report.tasks)]
    return "\n".join(lines)


def _review_comment(state: GraphState) -> str | None:
    sections: list[str] = []
    review = review_from_state(state)
    if review is not None:
        block = [
            "## Review",
            "",
            f"- Verdict: `{review.verdict}`",
            f"- Summary: {review.summary.strip()}",
        ]
        minors = minor_findings(review)
        if minors:
            block += ["", "### Non-blocking findings", ""]
            block.append("\n\n".join(_finding_item(item) for item in minors))
        sections.append("\n".join(block))

    report = _implementation_report(state)
    if report is not None and report.deferred_minors:
        sections.append(_deferred_minors_section(report.deferred_minors))
    if report is not None and report.unfinished.strip():
        sections.append(_unfinished_section(report.unfinished))
    if review is not None and review.declined_to_judge:
        sections.append(_declined_to_judge_section(review.declined_to_judge))

    if not sections:
        return None
    return "\n\n".join(sections)


def _decisions_comment(state: GraphState) -> str | None:
    decisions = _agent_decisions(state)
    if not decisions:
        return None
    body = "\n\n---\n\n".join(_open_decision(item) for item in decisions)
    return "\n".join(
        [
            "## Decisions made without user input",
            "",
            "These were judgment calls with a defensible default; none blocked "
            "implementation.",
            "",
            body,
        ]
    )


def _open_decision(decision: Decision) -> str:
    return f"### {decision.topic}\n\n{_decision_body(decision)}"


def _decision_body(decision: Decision) -> str:
    parts: list[str] = []
    context = _single_line(decision.context)
    if context:
        parts += [context, ""]
    parts += [f"**Decision:** {_merged_decision(decision)}", ""]
    alternatives = _alternatives_block(decision.alternatives)
    if alternatives:
        parts.append(alternatives)
    return "\n".join(parts).rstrip()


def _merged_decision(decision: Decision) -> str:
    def sentence(text: str) -> str:
        text = _single_line(text)
        if text and text[-1] not in ".!?":
            text += "."
        return text

    return " ".join(
        sentence(part)
        for part in (decision.chosen, decision.rationale)
        if part.strip()
    )


def _alternatives_block(alternatives: list[str]) -> str:
    items = [_single_line(item) for item in alternatives]
    items = [item for item in items if item]
    if not items:
        return ""
    return "\n".join(["**Alternatives considered:**", *(f"- {item}" for item in items)])


def _finding_item(finding: Finding) -> str:
    location = finding.file or ""
    if location and finding.line is not None:
        location = f"{location}:{finding.line}"
    title = f"**[{finding.severity}] {finding.title}**"
    if location:
        title += f" (`{location}`)"
    detail = _single_line(finding.detail)
    return f"- {title}\n  {detail}" if detail else f"- {title}"
```

Replace `_task_verification_section`, `_deferred_minors_section`, and
`_finding_line` with:

```python
def _task_verification_section(tasks: list[TaskEvidence]) -> str:
    lines = ["## Task verification", ""]
    for task in tasks:
        lines.append(f"- **{_single_line(task.title)}**: `{task.status}`")
        if task.reason:
            lines.append(f"  - Reason: {_single_line(task.reason)}")
        for command in task.commands:
            result = "passed" if command.returncode == 0 else "failed"
            lines.append(f"  - `{_single_line(command.command)}` {result}")
        if task.files:
            lines.append("  - Files: " + ", ".join(f"`{path}`" for path in task.files))
        if task.notes:
            lines.append(f"  - Notes: {_single_line(task.notes)}")
    return "\n".join(lines)


def _deferred_minors_section(minors: list[Finding]) -> str:
    return "\n".join(
        [
            "## Deferred minors",
            "",
            "These non-blocking findings were left for a later change.",
            "",
            "\n\n".join(_finding_item(finding) for finding in minors),
        ]
    )
```

Delete `_evidence_comment`, `_decisions_section`, `_table_cell`,
`_finding_line`, `_fenced`, `_BACKTICKS`, and `_backtick_runs`. Update
`_note_missing_evidence` to say "one or more evidence comments" while keeping
the phrase "evidence comment" that the test matches.

- [ ] **Step 5: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_nodes_execution.py -q`

Expected: PASS.

- [ ] **Step 6: Format, lint, commit**

```bash
uv run ruff format src/super_bee tests
uv run ruff check src/super_bee tests
git add src/super_bee/nodes/publish.py tests/conftest.py tests/test_nodes_execution.py
git commit -m "refactor(publish): split evidence into three comments"
```

______________________________________________________________________

## Task 4: Collapse decisions at five or more

**Files:**

- Modify: `src/super_bee/nodes/publish.py`
- Test: `tests/test_nodes_execution.py`

**Interfaces:**

- Produces: `_collapsed_decision(decision) -> str`.

- Consumes: `_decision_body` and `DECISION_OPEN_LIMIT` from Task 3.

- [ ] **Step 1: Write the failing tests**

```python
def _decision(topic, chosen="Postgres", context="", rationale="Existing store."):
    return {
        "topic": topic,
        "context": context,
        "chosen": chosen,
        "rationale": rationale,
        "alternatives": ["SQLite"],
        "made_without_user_input": True,
    }


def test_four_decisions_stay_open(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [_decision(f"Decision {index}") for index in range(4)]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert decisions.count("<details>") == 0
    assert decisions.count("### Decision ") == 4


def test_five_decisions_collapse(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [_decision(f"Decision {index}") for index in range(5)]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert decisions.count("<details>") == 5
    assert "<summary><strong>Decision 0</strong>: Postgres</summary>" in decisions
    assert "\n---\n" not in decisions


def test_collapsed_decision_escapes_summary_html(fakes, state):
    register_worktree(fakes, state)
    state["decisions"] = [
        _decision("A < B & C", chosen="x & y"),
        *[_decision(f"Decision {index}") for index in range(4)],
    ]

    publish_issue(fakes.services, state)

    decisions = fakes.github.pr_comments[-1]
    assert "A &lt; B &amp; C" in decisions
    assert "x &amp; y" in decisions
```

- [ ] **Step 2: Run the tests and confirm they fail**

Run:
`uv run pytest tests/test_nodes_execution.py::test_four_decisions_stay_open tests/test_nodes_execution.py::test_five_decisions_collapse tests/test_nodes_execution.py::test_collapsed_decision_escapes_summary_html -v`

Expected: FAIL. All decisions render open and the summary does not exist.

- [ ] **Step 3: Implement**

Add `import html` at the top of `src/super_bee/nodes/publish.py`.

In `_decisions_comment`, choose the format by count:

```python
    if len(decisions) <= DECISION_OPEN_LIMIT:
        body = "\n\n---\n\n".join(_open_decision(item) for item in decisions)
    else:
        body = "\n\n".join(_collapsed_decision(item) for item in decisions)
```

Add:

```python
def _collapsed_decision(decision: Decision) -> str:
    topic = html.escape(decision.topic, quote=False)
    chosen = html.escape(_single_line(decision.chosen), quote=False)
    return "\n".join(
        [
            "<details>",
            f"<summary><strong>{topic}</strong>: {chosen}</summary>",
            "",
            _decision_body(decision),
            "",
            "</details>",
        ]
    )
```

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `uv run pytest tests/test_nodes_execution.py -q`

Expected: PASS.

- [ ] **Step 5: Format, lint, commit**

```bash
uv run ruff format src/super_bee tests
uv run ruff check src/super_bee tests
git add src/super_bee/nodes/publish.py tests/test_nodes_execution.py
git commit -m "feat(publish): collapse long decision lists"
```

______________________________________________________________________

## Task 5: Remove em dashes from needs-input comments

**Files:**

- Modify: `src/super_bee/nodes/needs_input.py:88-102`
- Test: `tests/test_nodes_execution.py:220-224`

**Interfaces:**

- Produces: needs-input comment lines that use a colon instead of an em dash.

- [ ] **Step 1: Write the failing test**

Add beside `test_needs_input_posts_comment_without_requeue`:

```python
def test_needs_input_comment_has_no_em_dash(fakes, state):
    request_input(fakes.services, state)

    body = fakes.github.issue_comments[-1].body
    assert "—" not in body
    assert (
        "**Database**: Postgres. The queue store already runs Postgres."
    ) in body
```

- [ ] **Step 2: Run the test and confirm it fails**

Run:
`uv run pytest tests/test_nodes_execution.py::test_needs_input_comment_has_no_em_dash -v`

Expected: FAIL. The decision line still contains an em dash.

- [ ] **Step 3: Implement**

In `needs_input.py`, change the decision line to a colon and a sentence:

```python
            f"- **{decision.topic}**: {decision.chosen}. {decision.rationale}"
```

Change the settled line to a colon:

```python
            f"- **{question.question}**: {settled_choice(question)}"
```

- [ ] **Step 4: Run the test and confirm it passes**

Run: `uv run pytest tests/test_nodes_execution.py -q`

Expected: PASS.

- [ ] **Step 5: Format, lint, commit**

```bash
uv run ruff format src/super_bee tests
uv run ruff check src/super_bee tests
git add src/super_bee/nodes/needs_input.py tests/test_nodes_execution.py
git commit -m "refactor(needs-input): remove em dashes"
```

______________________________________________________________________

## Task 6: Update the README and run the full gate

**Files:**

- Modify: `README.md:490-498`

- Test: `tests/` (whole suite)

- [ ] **Step 1: Update the README paragraph**

Replace the paragraph that describes one evidence comment and its decision table
with:

```markdown
Every judgment call made without the user is recorded on the pull request in
three comments. A verification comment states the canonical command and any
per-task command evidence. A review comment carries the verdict, summary,
non-blocking findings, deferred minors, unfinished work, and the reviewer's
declined-to-judge lines. A decisions comment gives each decision a short
section with its context, the decision and its reason, and the alternatives
considered; five or more decisions collapse behind `<details>`. The branch is
only ever pushed with `git push -u origin <branch>`; super-bee never
force-pushes or deletes a remote branch.
```

- [ ] **Step 2: Run the full suite**

Run: `uv run pytest -q`

Expected: PASS.

- [ ] **Step 3: Run the formatting and lint checks**

Run: `uv run ruff format --check src/super_bee tests` Run:
`uv run ruff check src/super_bee tests`

Expected: both PASS.

- [ ] **Step 4: Commit**

```bash
git add README.md
git commit -m "docs: describe the split PR comments"
```

______________________________________________________________________

## Self-Review Notes

- Spec coverage: three comments (Task 3), verification trim (Task 3), decisions
  context and layout (Tasks 1 and 4), findings rendering (Task 3), em dashes
  (Tasks 3 and 5), README (Task 6).
- Type consistency: `Decision.context` is produced in Task 1 and consumed in
  Task 3. `_decision_body` and `DECISION_OPEN_LIMIT` are produced in Task 3 and
  consumed in Task 4.
- The orphaned helpers `_fenced`, `_BACKTICKS`, and `_backtick_runs` are deleted
  in Task 3 so lint stays clean.
