# PR comment output design

## Intent

super-bee posts one large pull-request comment that mixes verification, review,
and decisions. It is long, noisy, and hard to read: raw test logs dominate, the
decision table crams four fields into narrow columns, and the review's
non-blocking findings render as one unbroken paragraph.

Split the output into one comment per concern, trim verification to what
matters, give each decision room to explain itself, and fix the finding
rendering.

## Goals

- Post three separate comments: verification, review, decisions.
- Verification states the command and that it passed. No logs, no exit code.
- Decisions render one section per decision: context, the decision and its
  reason merged, then the alternatives. Collapse when there are five or more.
- Non-blocking findings render as separate, readable items.
- No em dashes in any comment template.

## Non-goals

- No change to the graph order or the run lifecycle.
- No draft pull request before review. Comments still post at `publish`.
- No change to the review model's input, severity rules, or verdict logic.
- No change to `BrainstormResult`, `ReviewResult`, or `ImplementationReport`
  beyond adding `Decision.context`.

## Anti-goals

- Posting one combined evidence comment.
- Embedding raw command output in a passing verification comment.
- Reformatting decisions back into a table.

## Constraints

- The pull request only exists at `publish`, which runs after `review`. "As soon
  as available" therefore means "as separate comments at `publish`", not
  mid-run. Opening a draft PR earlier was considered and rejected: it adds a
  lifecycle to close on failure for a job nobody watches live.
- `Decision` is revalidated from checkpointed state, so a new field must have a
  default that keeps old payloads parsing.
- The decision comment's format is deterministic: it depends only on the number
  of decisions, not on their length.

## Approaches considered

### How to post

1. **Separate comments at `publish` (chosen).** Three upserts with distinct
   markers. Small, safe, no graph change. Fixes the noise and the merged blob.
2. **Open a draft PR after `verify`, post per phase.** Literal incremental
   posting. Rejected: a failed review leaves a draft PR that the failure path
   must close, and no one reads the PR mid-run.
3. **Post verification and review to the issue, decisions to the PR.** Rejected:
   splits the record and buries review findings where the PR reviewer will not
   look.

### How to lay out decisions

- **Rule-separated sections for four or fewer, collapsible `<details>` for five
  or more (chosen).** Few decisions stay visible; many decisions stay scannable
  because each summary states the choice.
- Always open sections: readable for a few, a wall for many.
- Always collapsible: simple, but hides three decisions that would have fit on
  screen.

Threshold is a plain count, so it is deterministic and testable.

## The changes

### 1. Three comments with their own markers

`publish` builds and posts three comments instead of one:

| Comment      | Marker                                    | Content                                                                                      |
| ------------ | ----------------------------------------- | -------------------------------------------------------------------------------------------- |
| Verification | `<!-- super-bee:verification -->`         | command and pass/fail                                                                        |
| Review       | `<!-- super-bee:review -->`               | verdict, summary, non-blocking findings, deferred minors, unfinished work, declined-to-judge |
| Decisions    | `<!-- super-bee:decisions -->` (existing) | decisions made without user input                                                            |

Each marker is added to `AGENT_MARKERS` so `human_answers` never treats these
comments as human input. Each comment is posted with its own retry budget. A
comment that cannot be posted after the attempts marks the run `partial`; the
others still post, and the existing issue note says the evidence comment is
incomplete.

A section with no content is skipped, so a run with no review or no decisions
posts fewer comments. The reuse path still posts nothing when state is empty.

### 2. Verification comment

```markdown
## Verification

✅ `npm test` passed
```

The run reaches `publish` only when the canonical command returned 0, so the
comment is always the passing case. The exit code stays in state for routing but
is not shown; it carries no information once the gate has passed.

### 3. Review comment

```markdown
## Review

**Verdict:** `approve`

### Summary

The production change matches the design and the plan...

### Non-blocking findings

- **[minor] Plan references a plan filename that does not exist** (`docs/superpowers/plans/2026-11-26-...-plan.md`)
  Task 1 lists and `git add`s `docs/...md`, but the committed file is `...-plan.md`.

- **[minor] Spec header and Process section contradict the committed filename and state** (`docs/...-design.md:5`)
  The committed spec is `...`, but its header still says `Date: 2026-11-23` and keeps `Status: proposed`.

## Deferred minors

These non-blocking findings were left for a later change.

- **[minor] Rename** (`file`)
  Shorter name.

## Unfinished work

The migration is not wired into CI.

## Reviewer declined to judge

The reviewer left these for a human decision.

- Concurrency is outside the spec.
```

A finding renders as a list item with the title and location on one line and the
detail on the next, and items are separated by a blank line. The detail is
collapsed to one line so it cannot break the list.

### 4. Decisions comment

`Decision` gains one field:

```python
context: str = Field(
    default="",
    description="What the decision was about and the constraint that forced it.",
)
```

The default keeps old checkpoints valid. `settled_decision()` copies the
question's `context` into it, and the brainstorm prompt asks for one or two
sentences of situation. `chosen` and `rationale` stay separate under the hood;
the merge into one "Decision" paragraph is presentation only. A settled decision
stores the same sentence as both `context` and `rationale`, so the comment
renders it once and omits the duplicate context paragraph.

With four or fewer decisions, a section per decision separated by rules:

```markdown
## Decisions made without user input

These were judgment calls with a defensible default; none blocked implementation.

### Disabled-marker reads

The disabled marker doubles as an expiry timestamp, and the old read path wrote
back to storage on every rating lookup.

**Decision:** Parse the marker and compare it to now, and never write. A
missing, non-string, non-numeric, or already-expired marker reads as not
disabled, because the issue says a malformed marker must not lock a provider
out.

**Alternatives considered:**
- Keep the write and only add the `NaN` guard
- Move expiry cleanup to startup or to `disable()`/`resetAll()`
- Delete the expired key with `storageDelete` instead of writing `'0'`

---

### Where the single disabled check lives
...
```

With five or more, one `<details>` per decision, with the choice in the summary:

```markdown
<details>
<summary><strong>Disabled-marker reads</strong>: parse and compare, never write</summary>

...context...

**Decision:** ...

**Alternatives considered:**
- ...

</details>
```

The summary interpolates `topic` and `chosen`, HTML-escaped. Alternatives are
omitted when none were recorded. A run with no decisions posts no decisions
comment.

### 5. Em dashes removed from comment templates

The hardcoded templates in `nodes/publish.py` and `nodes/needs_input.py` lose
every em dash:

- Task status becomes `**title**: `status``  instead of `**title** — `status ``.
- Task commands read `command passed` / `command failed`, no exit code.
- The empty-alternatives placeholder becomes `(none)`.
- The finding location moves into parentheses after the title.
- The needs-input decision and settled lines use a colon.

Prompt text and committed design documents are out of scope; only rendered
comments change.

## What is left to the builder

- Choose exact helper names; keep `publish.py` responsibilities small and
  testable.
- Update the README paragraph that describes the single evidence comment and its
  decision table.
- Update the tests that assert the old table, the old markers, and the old
  finding format, and add coverage for the threshold and the context field.
