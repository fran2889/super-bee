"""The Deep Agent backend used by every agent phase.

Each phase builds a fresh Deep Agent over the issue worktree. The vendored
skills live outside that worktree, so a :class:`CompositeBackend` mounts them
at ``/skills/``; they never appear in the target repository, the diff, or the
pull request.

Review is deliberately not a Deep Agent: it is a fresh-context chat-model call
with structured output and no tools, so it can judge the change without
changing it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from deepagents import FilesystemPermission, create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage

from coder_bee import prompts
from coder_bee.commands import CommandRunner
from coder_bee.config import ResolvedConfig
from coder_bee.errors import CoderBeeError
from coder_bee.github import Comment, Issue
from coder_bee.models import build_chat_model
from coder_bee.schemas import (
    BrainstormResult,
    BuilderCheckResult,
    Finding,
    NameResult,
    ReviewResult,
)
from coder_bee.tools import CommandPolicy, make_run_command_tool

SKILLS_PATH = "/skills/"
SKILLS_READ_ONLY = (
    FilesystemPermission(operations=["write"], paths=[f"{SKILLS_PATH}**"], mode="deny"),
)
WORKTREE_READ_ONLY = FilesystemPermission(
    operations=["write"], paths=["/**"], mode="deny"
)


class AgentError(CoderBeeError):
    """Raised when an agent returns something the backend cannot interpret."""


@dataclass(frozen=True, slots=True)
class AgentContext:
    """The per-run inputs shared by every agent phase."""

    issue: Issue
    human_answers: Sequence[Comment]
    previous_questions: str
    instructions: str
    worktree: Path


class AgentBackend(Protocol):
    """The agent operations the workflow graph calls."""

    def name(
        self, ctx: AgentContext, previous: str = "", reason: str = ""
    ) -> NameResult: ...

    def brainstorm(self, ctx: AgentContext) -> BrainstormResult: ...

    def design(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        path: Path,
        previous_error: str = "",
    ) -> None: ...

    def plan(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        design: str,
        path: Path,
        previous_error: str = "",
    ) -> None: ...

    def builder_check(
        self, ctx: AgentContext, design: str, path: Path
    ) -> BuilderCheckResult: ...

    def implement(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        findings: Sequence[Finding] = (),
    ) -> str: ...

    def review(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        diff: str,
        verification_output: str,
    ) -> ReviewResult: ...

    def publish(
        self,
        ctx: AgentContext,
        tools: Sequence[Any],
        *,
        branch: str,
        base: str,
    ) -> str: ...


class DeepAgentBackend:
    """An :class:`AgentBackend` backed by ``create_deep_agent``."""

    def __init__(
        self,
        config: ResolvedConfig,
        *,
        skills_dir: Path,
        runner: CommandRunner | None,
        session_id: str,
    ) -> None:
        self.config = config
        self.skills_dir = Path(skills_dir)
        self.runner = runner
        self.session_id = session_id

    def name(
        self, ctx: AgentContext, previous: str = "", reason: str = ""
    ) -> NameResult:
        prompt = prompts.name_prompt(ctx.issue, ctx.instructions, previous, reason)
        agent = self._agent(
            ctx,
            response_format=NameResult,
            read_only_worktree=True,
        )
        result = self._invoke(agent, prompt)
        structured = result.get("structured_response")
        if not isinstance(structured, NameResult):
            raise AgentError("naming agent returned no structured response")
        return structured

    def brainstorm(self, ctx: AgentContext) -> BrainstormResult:
        prompt = prompts.brainstorm_prompt(
            ctx.issue, ctx.human_answers, ctx.previous_questions, ctx.instructions
        )
        agent = self._agent(ctx, response_format=BrainstormResult)
        result = self._invoke(agent, prompt)
        structured = result.get("structured_response")
        if not isinstance(structured, BrainstormResult):
            raise AgentError("brainstorm agent returned no structured response")
        return structured

    def design(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        path: Path,
        previous_error: str = "",
    ) -> None:
        prompt = prompts.design_prompt(
            ctx.issue,
            brainstorm,
            _virtual_path(ctx.worktree, path),
            ctx.instructions,
            previous_error,
        )
        self._invoke(self._agent(ctx, writable_path=path), prompt)

    def plan(
        self,
        ctx: AgentContext,
        brainstorm: BrainstormResult,
        design: str,
        path: Path,
        previous_error: str = "",
    ) -> None:
        prompt = prompts.plan_prompt(
            ctx.issue,
            brainstorm,
            design,
            _virtual_path(ctx.worktree, path),
            ctx.instructions,
            previous_error,
        )
        self._invoke(self._agent(ctx, writable_path=path), prompt)

    def builder_check(
        self, ctx: AgentContext, design: str, path: Path
    ) -> BuilderCheckResult:
        prompt = prompts.builder_check_prompt(
            ctx.issue,
            _virtual_path(ctx.worktree, path),
            ctx.instructions,
        )
        agent = self._agent(
            ctx,
            response_format=BuilderCheckResult,
            read_only_worktree=True,
        )
        result = self._invoke(agent, prompt)
        structured = result.get("structured_response")
        if not isinstance(structured, BuilderCheckResult):
            raise AgentError("builder check agent returned no structured response")
        return structured

    def implement(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        findings: Sequence[Finding] = (),
    ) -> str:
        if self.runner is None:
            raise AgentError("implement requires a command runner")
        if findings:
            prompt = _with_documents(
                prompts.fix_prompt(ctx.issue, findings, ctx.instructions), design, plan
            )
        else:
            prompt = prompts.implement_prompt(ctx.issue, design, plan, ctx.instructions)
        tool = make_run_command_tool(
            ctx.worktree,
            CommandPolicy.from_commands(self.config.allowed_commands),
            self.runner,
        )
        return _last_text(self._invoke(self._agent(ctx, tools=[tool]), prompt))

    def review(
        self,
        ctx: AgentContext,
        design: str,
        plan: str,
        diff: str,
        verification_output: str,
    ) -> ReviewResult:
        prompt = prompts.review_prompt(
            ctx.issue,
            design,
            plan,
            diff,
            verification_output,
            ctx.instructions,
        )
        model = self._chat_model(
            self.config.review_model,
            needs_tools=False,
            needs_structured_output=True,
        )
        result = model.with_structured_output(ReviewResult).invoke(prompt)
        if not isinstance(result, ReviewResult):
            raise AgentError("review model returned an unexpected result")
        return result

    def publish(
        self,
        ctx: AgentContext,
        tools: Sequence[Any],
        *,
        branch: str,
        base: str,
    ) -> str:
        prompt = prompts.publish_prompt(
            ctx.issue, ctx.instructions, branch=branch, base=base
        )
        agent = self._agent(ctx, tools=tools, read_only_worktree=True)
        return _last_text(self._invoke(agent, prompt))

    def _agent(
        self,
        ctx: AgentContext,
        *,
        response_format: type[Any] | None = None,
        tools: Sequence[Any] | None = None,
        read_only_worktree: bool = False,
        writable_path: Path | None = None,
    ) -> Any:
        permissions = list(SKILLS_READ_ONLY)
        if writable_path is not None:
            relative = _virtual_path(ctx.worktree, writable_path)
            permissions.insert(
                0,
                FilesystemPermission(
                    operations=["write"], paths=[relative], mode="allow"
                ),
            )
            permissions.append(WORKTREE_READ_ONLY)
        if read_only_worktree:
            permissions.append(WORKTREE_READ_ONLY)
        kwargs: dict[str, Any] = {
            "model": self._chat_model(self.config.model),
            "backend": self._backend(ctx.worktree),
            "skills": [SKILLS_PATH],
            "permissions": permissions,
        }
        if response_format is not None:
            kwargs["response_format"] = response_format
        if tools:
            kwargs["tools"] = list(tools)
        return create_deep_agent(**kwargs)

    def _chat_model(
        self,
        spec: str,
        *,
        needs_tools: bool = True,
        needs_structured_output: bool = False,
    ) -> BaseChatModel:
        return build_chat_model(
            spec,
            session_id=self.session_id,
            needs_tools=needs_tools,
            needs_structured_output=needs_structured_output,
        )

    def _backend(self, worktree: Path) -> CompositeBackend:
        return CompositeBackend(
            default=FilesystemBackend(root_dir=worktree),
            routes={SKILLS_PATH: FilesystemBackend(root_dir=self.skills_dir)},
        )

    @staticmethod
    def _invoke(agent: Any, prompt: str) -> dict[str, Any]:
        return agent.invoke({"messages": [{"role": "user", "content": prompt}]})


def _virtual_path(worktree: Path, path: Path) -> str:
    """Return the workspace path the filesystem backend and rules address.

    The backend is rooted at the worktree, so agents see and write
    worktree-relative paths, never host-absolute ones. The prompt and the
    matching allow rule must name this same path.
    """
    try:
        return "/" + Path(path).relative_to(worktree).as_posix()
    except ValueError as exc:
        raise AgentError(f"{path} is outside the worktree {worktree}") from exc


def _with_documents(prompt: str, design: str, plan: str) -> str:
    """Append the settled design and plan to a fix-round prompt."""
    return f"""{prompt.rstrip()}

## Design document

{design.strip() or "(none)"}

## Implementation plan

{plan.strip() or "(none)"}
"""


def _last_text(result: dict[str, Any]) -> str:
    messages = result.get("messages")
    if not messages:
        raise AgentError("agent returned no messages")
    text = _message_text(messages[-1])
    if not text.strip():
        raise AgentError("agent returned an empty final message")
    return text


def _message_text(message: Any) -> str:
    if isinstance(message, BaseMessage):
        content: Any = message.text
    elif isinstance(message, dict):
        content = message.get("content", "")
    else:
        content = getattr(message, "content", message)

    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content)
