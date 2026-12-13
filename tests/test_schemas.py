# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import json

import pytest
from pydantic import ValidationError

from super_bee.schemas import (
    BrainstormResult,
    BuilderAnswer,
    BuilderCheckResult,
    CommandEvidence,
    Decision,
    Finding,
    ImplementationReport,
    Question,
    ReviewResult,
    TaskEvidence,
    TaskReviewResult,
)

MODEL_FIELDS = [
    (BuilderAnswer, ("question", "answer", "location")),
    (
        BuilderCheckResult,
        ("answered", "minor_decisions", "blocking_questions"),
    ),
    (CommandEvidence, ("command", "returncode", "output_tail")),
    (
        TaskEvidence,
        ("title", "status", "commands", "files", "notes", "reason"),
    ),
    (
        TaskReviewResult,
        (
            "spec_compliance",
            "quality",
            "summary",
            "findings",
            "declined_to_judge",
        ),
    ),
    (
        ImplementationReport,
        (
            "mode",
            "tasks",
            "rulings",
            "deferred_minors",
            "summary",
            "unfinished",
        ),
    ),
    (
        Decision,
        (
            "topic",
            "context",
            "chosen",
            "rationale",
            "alternatives",
            "made_without_user_input",
        ),
    ),
    (
        Question,
        (
            "question",
            "context",
            "options",
            "recommendation",
            "has_clear_best_candidate",
        ),
    ),
    (BrainstormResult, ("summary", "approach", "decisions", "open_questions")),
    (Finding, ("severity", "title", "file", "line", "detail", "suggested_fix")),
    (ReviewResult, ("verdict", "summary", "findings", "declined_to_judge")),
]


def test_decision_defaults_to_user_free():
    decision = Decision(topic="t", chosen="c", rationale="r")
    assert decision.made_without_user_input is True
    assert decision.alternatives == []


def test_decision_context_defaults_to_empty():
    decision = Decision(topic="t", chosen="c", rationale="r")
    assert decision.context == ""


def test_decision_can_record_human_input():
    decision = Decision(
        topic="database",
        chosen="Postgres",
        rationale="the maintainer asked for it",
        made_without_user_input=False,
    )
    assert decision.made_without_user_input is False


def test_question_defaults():
    question = Question(question="q", context="c", has_clear_best_candidate=False)
    assert question.options == []
    assert question.recommendation is None


def test_question_requires_best_candidate_flag():
    with pytest.raises(ValidationError):
        Question(question="q", context="c")  # pyright: ignore[reportCallIssue]


def test_brainstorm_round_trip():
    result = BrainstormResult(
        summary="s", approach="a", decisions=[], open_questions=[]
    )
    assert result.open_questions == []
    assert BrainstormResult.model_validate(result.model_dump()) == result


def test_finding_severity_is_restricted():
    with pytest.raises(ValidationError):
        Finding(severity="blocker", title="t", detail="d")

    for severity in ("critical", "major", "minor"):
        finding = Finding(severity=severity, title="t", detail="d")
        assert finding.file is None
        assert finding.line is None
        assert finding.suggested_fix is None


def test_review_verdict_is_restricted():
    with pytest.raises(ValidationError):
        ReviewResult(verdict="maybe", summary="s", findings=[])

    result = ReviewResult(verdict="approve", summary="s", findings=[])
    assert result.findings == []


def test_models_serialize_to_json():
    result = ReviewResult(
        verdict="changes_requested",
        summary="s",
        findings=[
            Finding(severity="major", title="t", detail="d", file="a.py", line=3)
        ],
    )
    payload = json.loads(result.model_dump_json())
    assert payload["findings"][0]["line"] == 3


@pytest.mark.parametrize(("model", "fields"), MODEL_FIELDS)
def test_every_field_has_a_description(model, fields):
    assert tuple(model.model_fields) == fields
    for name in fields:
        description = model.model_fields[name].description
        assert description, f"{model.__name__}.{name} has no description"


def test_review_result_defaults_declined_to_judge_to_empty():
    result = ReviewResult(verdict="approve", summary="ok", findings=[])
    assert result.declined_to_judge == []


def test_implementation_report_round_trips():
    report = ImplementationReport(
        tasks=[
            TaskEvidence(
                title="Add the table",
                status="done",
                commands=[CommandEvidence(command="pytest -q", returncode=0)],
            )
        ],
        summary="done",
    )
    again = ImplementationReport.model_validate(report.model_dump())
    assert again.tasks[0].status == "done"
    assert again.mode == "plan"


def test_builder_check_result_defaults_to_empty_lists():
    result = BuilderCheckResult()
    assert result.answered == [] and result.minor_decisions == []
    assert result.blocking_questions == []
