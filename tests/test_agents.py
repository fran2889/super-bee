import re
import shutil
from pathlib import Path

import pytest
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.messages import AIMessage
from langgraph.prebuilt.tool_node import ToolRuntime

from coder_bee import agents
from coder_bee.config import ResolvedConfig
from coder_bee.github import Comment, Issue
from coder_bee.schemas import (
    BrainstormResult,
    BuilderCheckResult,
    Finding,
    NameResult,
    ReviewResult,
)


def cfg(tmp_path) -> ResolvedConfig:
    return ResolvedConfig(
        model="test:main",
        review_model="test:reviewer",
        allowed_commands=("uv run pytest",),
        instructions="repo instructions",
    )


def ctx(tmp_path) -> agents.AgentContext:
    issue = Issue(
        number=7,
        title="Add widgets",
        body="We need widgets.",
        url="https://github.com/acme/widgets/issues/7",
        state="OPEN",
        labels=("agent:ready",),
        comments=(),
    )
    return agents.AgentContext(
        issue=issue,
        human_answers=[
            Comment(
                author="octocat",
                body="Use Postgres",
                url="https://github.com/acme/widgets/issues/7#issuecomment-1",
                created_at="2026-11-25T00:00:00Z",
            )
        ],
        previous_questions="Which DB should we use?",
        instructions="ctx instructions",
        worktree=tmp_path,
    )


def brainstorm_result() -> BrainstormResult:
    return BrainstormResult(summary="S", approach="A", decisions=[], open_questions=[])


def patch_model(monkeypatch, model, seen=None):
    def fake_build(spec, *, session_id, **kwargs):
        if seen is not None:
            seen["model_spec"] = spec
            seen["session_id"] = session_id
            seen["model_options"] = kwargs
        return model

    monkeypatch.setattr(agents, "build_chat_model", fake_build)


class FakeRunner:
    def run(self, argv, **kw):
        raise AssertionError("the tool must not run during a composition test")


def _document_path_named_in(prompt: str) -> str:
    match = re.search(r"Write the complete document to `([^`]+)`", prompt)
    assert match is not None, "the prompt must name the document path"
    return match.group(1)


def _write_through_permissions(seen, path: str, content: str):
    middleware = FilesystemMiddleware(
        backend=seen["backend"], permissions=seen["permissions"]
    )
    write_tool = next(tool for tool in middleware.tools if tool.name == "write_file")

    class Stream:
        def write(self, _chunk):
            pass

    runtime = ToolRuntime(
        state={},
        context=None,
        config={},
        stream_writer=Stream(),
        tool_call_id="call-1",
        store=None,
    )
    return write_tool.func(path, content, runtime)


def test_brainstorm_uses_structured_output_and_skill_route(monkeypatch, tmp_path):
    seen = {}
    result = brainstorm_result()

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"structured_response": result}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object(), seen)

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.brainstorm(ctx(tmp_path))

    assert out is result
    assert seen["model_spec"] == "test:main"
    assert seen["session_id"] == "s"
    assert seen["model_options"] == {
        "needs_tools": True,
        "needs_structured_output": False,
    }
    assert seen["response_format"].__name__ == "BrainstormResult"
    assert seen["skills"] == ["/skills/"]
    assert isinstance(seen["backend"], agents.CompositeBackend)
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "Which DB should we use?" in prompt
    assert "Use Postgres" in prompt
    assert "ctx instructions" in prompt


def test_name_uses_structured_output_and_denies_writes(monkeypatch, tmp_path):
    seen = {}
    result = NameResult(branch="fix/callback", rationale="Matches the repo.")

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"structured_response": result}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.name(ctx(tmp_path), "agent/issue-7-x", "already exists")

    assert out is result
    assert seen["response_format"].__name__ == "NameResult"
    denied = {
        (p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]
    }
    assert ("deny", ("write",), ("/**",)) in denied
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "agent/issue-7-x" in prompt
    assert "already exists" in prompt


def test_design_lets_the_agent_write_the_document(monkeypatch, tmp_path):
    seen = {}
    skills_dir = tmp_path / "skills"
    path = tmp_path / "docs" / "specs" / "design.md"

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="wrote the design")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=skills_dir, runner=None, session_id="s"
    )
    out = backend.design(
        ctx(tmp_path), brainstorm_result(), path, "the design file is missing"
    )

    assert out is None
    assert seen["skills"] == ["/skills/"]
    assert seen["backend"].default.cwd == tmp_path.resolve()
    assert seen["backend"].routes["/skills/"].cwd == skills_dir.resolve()
    assert [
        (p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]
    ] == [
        ("allow", ("write",), ("/docs/specs/design.md",)),
        ("deny", ("write",), ("/skills/**",)),
        ("deny", ("write",), ("/**",)),
    ]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "# Design: Add widgets" in prompt
    assert "the design file is missing" in prompt

    result = _write_through_permissions(
        seen, _document_path_named_in(prompt), "# Design\n"
    )

    assert result.status == "success"
    assert path.read_text() == "# Design\n"


def test_design_rejects_a_path_outside_the_worktree(monkeypatch, tmp_path):
    def no_agent(**kw):
        raise AssertionError("an out-of-worktree path must not build an agent")

    monkeypatch.setattr(agents, "create_deep_agent", no_agent)

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    with pytest.raises(agents.AgentError, match="outside the worktree"):
        backend.design(
            ctx(tmp_path), brainstorm_result(), tmp_path.parent / "design.md"
        )


def test_skills_are_read_only_for_every_agent_phase(monkeypatch, tmp_path):
    seen = {}
    skills_dir = tmp_path / "skills"
    shutil.copytree(Path("skills"), skills_dir)
    skill_file = skills_dir / "brainstorming" / "SKILL.md"
    original = skill_file.read_text()

    class FakeAgent:
        def invoke(self, payload):
            return {"messages": [AIMessage(content="# Design")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    worktree = tmp_path / "worktree"
    worktree.mkdir()
    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=skills_dir, runner=None, session_id="s"
    )
    backend.design(ctx(worktree), brainstorm_result(), worktree / "design.md")

    permissions = seen["permissions"]
    assert any(
        "write" in permission.operations
        and "/skills/**" in permission.paths
        and permission.mode == "deny"
        for permission in permissions
    )

    middleware = FilesystemMiddleware(backend=seen["backend"], permissions=permissions)
    write_tool = next(tool for tool in middleware.tools if tool.name == "write_file")

    class Stream:
        def write(self, _chunk):
            pass

    runtime = ToolRuntime(
        state={},
        context=None,
        config={},
        stream_writer=Stream(),
        tool_call_id="call-1",
        store=None,
    )
    result = write_tool.func("/skills/brainstorming/SKILL.md", "pwned", runtime)

    assert result.status == "error"
    assert "permission denied" in result.content
    assert skill_file.read_text() == original


def test_plan_lets_the_agent_write_the_document(monkeypatch, tmp_path):
    seen = {}
    path = tmp_path / "docs" / "plans" / "plan.md"

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="wrote the plan")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.plan(ctx(tmp_path), brainstorm_result(), "# Design", path)

    assert out is None
    assert [
        (p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]
    ] == [
        ("allow", ("write",), ("/docs/plans/plan.md",)),
        ("deny", ("write",), ("/skills/**",)),
        ("deny", ("write",), ("/**",)),
    ]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "writing-plans" in prompt
    assert "# Design" in prompt

    result = _write_through_permissions(
        seen, _document_path_named_in(prompt), "# Plan\n"
    )

    assert result.status == "success"
    assert path.read_text() == "# Plan\n"


def test_implement_adds_run_command_tool(monkeypatch, tmp_path):
    seen = {}

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="implemented")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path),
        skills_dir=tmp_path / "skills",
        runner=FakeRunner(),
        session_id="s",
    )
    out = backend.implement(ctx(tmp_path), design="# Design", plan="# Plan")

    assert out == "implemented"
    assert [tool.name for tool in seen["tools"]] == ["run_command"]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "# Design" in prompt
    assert "# Plan" in prompt


def test_implement_uses_fix_prompt_for_review_findings(monkeypatch, tmp_path):
    seen = {}

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="fixed")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path),
        skills_dir=tmp_path / "skills",
        runner=FakeRunner(),
        session_id="s",
    )
    out = backend.implement(
        ctx(tmp_path),
        design="# Settled design\n\nUse Postgres.",
        plan="# Settled plan\n\nWrite the failing test first.",
        findings=[
            Finding(
                severity="major",
                title="Missing regression test",
                detail="The fix has no test.",
            )
        ],
    )

    assert out == "fixed"
    assert "run_command" in [tool.name for tool in seen["tools"]]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "Fix review findings" in prompt
    assert "Missing regression test" in prompt
    assert "receiving-code-review" in prompt
    assert "# Settled design" in prompt
    assert "Use Postgres." in prompt
    assert "# Settled plan" in prompt
    assert "Write the failing test first." in prompt


def test_implement_requires_a_command_runner(monkeypatch, tmp_path):
    def no_agent(**kw):
        raise AssertionError("implement must not build an agent without a runner")

    monkeypatch.setattr(agents, "create_deep_agent", no_agent)
    patch_model(monkeypatch, object())

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    with pytest.raises(agents.AgentError):
        backend.implement(ctx(tmp_path), design="# Design", plan="# Plan")


def test_publish_passes_tools_and_returns_the_final_message(monkeypatch, tmp_path):
    seen = {}

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"messages": [AIMessage(content="opened")]}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    tool = object()
    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.publish(ctx(tmp_path), [tool], branch="fix/callback", base="main")

    assert out == "opened"
    assert seen["tools"] == [tool]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "`fix/callback`" in prompt
    assert "`main`" in prompt
    denied = {
        (p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]
    }
    assert ("deny", ("write",), ("/**",)) in denied


def test_review_uses_plain_review_model_with_structured_output(monkeypatch, tmp_path):
    seen = {}
    result = ReviewResult(verdict="approve", summary="Looks good.", findings=[])

    class Structured:
        def invoke(self, prompt):
            seen["prompt"] = prompt
            return result

    class FakeChat:
        def with_structured_output(self, schema):
            seen["schema"] = schema
            return Structured()

    def fake_build(spec, *, session_id, **kwargs):
        seen["spec"] = spec
        seen["session_id"] = session_id
        seen["options"] = kwargs
        return FakeChat()

    def no_agent(**kw):
        raise AssertionError("review must not build a Deep Agent")

    monkeypatch.setattr(agents, "build_chat_model", fake_build)
    monkeypatch.setattr(agents, "create_deep_agent", no_agent)

    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.review(
        ctx(tmp_path),
        design="# Design",
        plan="# Plan",
        diff="diff --git a/a.py b/a.py",
        verification_output="exit_code=0",
    )

    assert out is result
    assert seen["schema"] is ReviewResult
    assert seen["spec"] == "test:reviewer"
    assert seen["session_id"] == "s"
    assert seen["options"] == {
        "needs_tools": False,
        "needs_structured_output": True,
    }
    assert "diff --git a/a.py b/a.py" in seen["prompt"]
    assert "exit_code=0" in seen["prompt"]


def test_builder_check_reads_the_virtual_path_without_writing(monkeypatch, tmp_path):
    seen = {}
    result = BuilderCheckResult()

    class FakeAgent:
        def invoke(self, payload):
            seen["payload"] = payload
            return {"structured_response": result}

    def fake_create(**kw):
        seen.update(kw)
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    path = tmp_path / "docs" / "specs" / "design.md"
    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    out = backend.builder_check(ctx(tmp_path), "# Design", path)

    assert out is result
    assert seen["response_format"].__name__ == "BuilderCheckResult"
    assert [
        (p.mode, tuple(p.operations), tuple(p.paths)) for p in seen["permissions"]
    ] == [
        ("deny", ("write",), ("/skills/**",)),
        ("deny", ("write",), ("/**",)),
    ]
    prompt = seen["payload"]["messages"][-1]["content"]
    assert "/docs/specs/design.md" in prompt
    assert "builder-check-prompt" in prompt
    assert str(path) not in prompt


def test_builder_check_requires_a_structured_response(monkeypatch, tmp_path):
    class FakeAgent:
        def invoke(self, payload):
            return {"messages": [AIMessage(content="nothing important left")]}

    def fake_create(**kw):
        return FakeAgent()

    monkeypatch.setattr(agents, "create_deep_agent", fake_create)
    patch_model(monkeypatch, object())

    path = tmp_path / "docs" / "specs" / "design.md"
    backend = agents.DeepAgentBackend(
        cfg(tmp_path), skills_dir=tmp_path / "skills", runner=None, session_id="s"
    )
    with pytest.raises(agents.AgentError, match="builder check"):
        backend.builder_check(ctx(tmp_path), "# Design", path)
