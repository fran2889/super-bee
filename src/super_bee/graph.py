# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Assembly of the deterministic workflow graph.

LangGraph owns the control flow: the graph decides between asking for input, looping
through another implementation round, publishing, and failing. Nodes are thin adapters
over :mod:`super_bee.nodes`, and every failure after the claim is routed to
:func:`~super_bee.nodes.fail.fail_issue` for cleanup.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from super_bee.agents import DeepAgentBackend
from super_bee.claims import ClaimStore
from super_bee.commands import SubprocessRunner
from super_bee.config import (
    GlobalConfig,
    RepoConfig,
    ResolvedConfig,
    resolve_allowed_commands,
    resolve_config,
)
from super_bee.errors import InputError
from super_bee.github import GitHub
from super_bee.gitops import prepare_checkout
from super_bee.models import validate_models
from super_bee.nodes.brainstorm import brainstorm_issue, route_after_brainstorm
from super_bee.nodes.claim import claim_issue
from super_bee.nodes.design import write_design
from super_bee.nodes.design_check import check_design, route_after_design_check
from super_bee.nodes.fail import fail_issue
from super_bee.nodes.implement import implement_issue
from super_bee.nodes.name import name_branch
from super_bee.nodes.needs_input import request_input
from super_bee.nodes.plan import write_plan
from super_bee.nodes.prepare import prepare_worktree, route_after_prepare
from super_bee.nodes.publish import publish_issue
from super_bee.nodes.resolve import resolve_issue
from super_bee.nodes.review import review_issue, route_after_review
from super_bee.nodes.verify import route_after_verify, verify_issue
from super_bee.services import Services
from super_bee.skills import skills_dir, verify_manifest
from super_bee.state import GraphState
from super_bee.targets import IssueSpec, RepoSpec, parse_target
from super_bee.verify import detect_families, resolve_verify_command

__all__ = [
    "build_graph",
    "make_graph",
    "route_after_brainstorm",
    "route_after_design_check",
    "route_after_prepare",
    "route_after_review",
    "route_after_verify",
]

_REQUIRED_KEYS = ("issue_url", "repo", "claim_source", "config", "global_config")
logger = logging.getLogger("super_bee")


def _logged(name: str, node: Callable[[GraphState], dict[str, Any]]) -> Any:
    """Log a node's start and result on the default ``super_bee`` logger.

    LangGraph types ``add_node`` as a union of callable protocols, and pyright cannot
    match a plain function against them (it reads the ``state`` parameter as keyword-
    only). The wrapper stays typed at this boundary and is handed to ``add_node`` as
    ``Any``; the node functions themselves remain fully checked.
    """

    def logged(state: GraphState) -> dict[str, Any]:
        issue = (state.get("issue") or {}).get("number") or state.get("issue_url", "?")
        logger.info("issue=%s phase=%s start", issue, name)
        try:
            result = node(state)
        except Exception as exc:
            logger.info("issue=%s phase=%s failed error=%s", issue, name, exc)
            raise
        if result.get("error"):
            logger.info("issue=%s phase=%s done error=%s", issue, name, result["error"])
        elif result.get("outcome"):
            logger.info(
                "issue=%s phase=%s done outcome=%s",
                issue,
                name,
                result["outcome"],
            )
        else:
            logger.info("issue=%s phase=%s done", issue, name)
        return result

    logged.__name__ = f"logged_{name}"
    return logged


def build_graph(
    services: Services,
    checkpointer: Any | None = None,
) -> CompiledStateGraph[GraphState, None, GraphState, GraphState]:
    """Compile the workflow graph for one issue's services."""
    builder: StateGraph[GraphState, None, GraphState, GraphState] = StateGraph(
        GraphState
    )

    builder.add_node("resolve", _logged("resolve", partial(resolve_issue, services)))
    builder.add_node(
        "claim", _logged("claim", _guard("claim", partial(claim_issue, services)))
    )
    builder.add_node(
        "prepare",
        _logged("prepare", _guard("prepare", partial(prepare_worktree, services))),
    )
    builder.add_node(
        "name", _logged("name", _guard("name", partial(name_branch, services)))
    )
    builder.add_node(
        "brainstorm",
        _logged(
            "brainstorm", _guard("brainstorm", partial(brainstorm_issue, services))
        ),
    )
    builder.add_node(
        "design", _logged("design", _guard("design", partial(write_design, services)))
    )
    builder.add_node(
        "design_check",
        _logged(
            "design_check", _guard("design_check", partial(check_design, services))
        ),
    )
    builder.add_node(
        "plan", _logged("plan", _guard("plan", partial(write_plan, services)))
    )
    builder.add_node(
        "implement",
        _logged("implement", _guard("implement", partial(implement_issue, services))),
    )
    builder.add_node(
        "verify", _logged("verify", _guard("verify", partial(verify_issue, services)))
    )
    builder.add_node(
        "review", _logged("review", _guard("review", partial(review_issue, services)))
    )
    builder.add_node(
        "publish",
        _logged("publish", _guard("publish", partial(publish_issue, services))),
    )
    builder.add_node(
        "request_input",
        _logged(
            "request_input", _guard("request_input", partial(request_input, services))
        ),
    )
    builder.add_node(
        "failed", _logged("failed", _guard("failed", partial(fail_issue, services)))
    )

    builder.add_edge(START, "resolve")
    _forward(builder, "resolve", "claim")
    _forward(builder, "claim", "prepare")
    builder.add_conditional_edges(
        "prepare",
        route_after_prepare,
        {"publish": "publish", "name": "name", "failed": "failed"},
    )
    _forward(builder, "name", "brainstorm")
    builder.add_conditional_edges(
        "brainstorm",
        route_after_brainstorm,
        {"request_input": "request_input", "design": "design", "failed": "failed"},
    )
    _forward(builder, "design", "design_check")
    builder.add_conditional_edges(
        "design_check",
        route_after_design_check,
        {"request_input": "request_input", "plan": "plan", "failed": "failed"},
    )
    _forward(builder, "plan", "implement")
    _forward(builder, "implement", "verify")
    builder.add_conditional_edges(
        "verify",
        lambda state: route_after_verify(state, services.config.max_review_rounds),
        {"review": "review", "implement": "implement", "failed": "failed"},
    )
    builder.add_conditional_edges(
        "review",
        lambda state: route_after_review(state, services.config.max_review_rounds),
        {"publish": "publish", "implement": "implement", "failed": "failed"},
    )
    builder.add_conditional_edges(
        "publish",
        _after_publish,
        {"failed": "failed", END: END},
    )
    builder.add_conditional_edges(
        "request_input",
        lambda state: "failed" if state.get("error") else END,
        {"failed": "failed", END: END},
    )
    builder.add_edge("failed", END)

    return builder.compile(checkpointer=checkpointer)


def make_graph(
    config: RunnableConfig,
) -> CompiledStateGraph[GraphState, None, GraphState, GraphState]:
    """Build the graph from the configurable values supplied by ``langgraph.json``."""
    configurable = dict(config.get("configurable") or {})
    for key in _REQUIRED_KEYS:
        if key not in configurable:
            raise InputError(f"make_graph requires config['configurable'][{key!r}]")
    _validate_targets(configurable)
    return build_graph(_services_from_configurable(configurable))


def _guard(
    name: str, node: Callable[[GraphState], dict[str, Any]]
) -> Callable[[GraphState], dict[str, Any]]:
    """Turn any node exception into state the failure edge can act on."""

    def guarded(state: GraphState) -> dict[str, Any]:
        try:
            return node(state)
        except Exception as exc:  # noqa: BLE001 - the graph records the failure
            return {"error": f"{name}: {type(exc).__name__}: {exc}"}

    guarded.__name__ = f"guarded_{name}"
    return guarded


def _forward(
    builder: StateGraph[GraphState, None, GraphState, GraphState],
    node: str,
    next_node: str,
) -> None:
    """Add an edge that detours to ``failed`` when ``state['error']`` is set."""

    def route(state: GraphState) -> str:
        return "failed" if state.get("error") else next_node

    builder.add_conditional_edges(
        node,
        route,
        {"failed": "failed", next_node: next_node},
    )


def _after_publish(state: GraphState) -> str:
    if state.get("error") or state.get("outcome") == "failed":
        return "failed"
    return END


def _validate_targets(configurable: Mapping[str, Any]) -> None:
    issue = parse_target(configurable["issue_url"])
    if not isinstance(issue, IssueSpec):
        raise InputError("issue_url must point at a GitHub issue")
    repo = parse_target(configurable["repo"])
    if not isinstance(repo, RepoSpec):
        raise InputError("repo must name a GitHub repository")
    if configurable["claim_source"] not in ("queue", "explicit"):
        raise InputError("claim_source must be 'queue' or 'explicit'")


def _services_from_configurable(configurable: Mapping[str, Any]) -> Services:
    """Build a real :class:`Services` for a standalone ``langgraph`` run."""
    repo = parse_target(configurable["repo"])
    if not isinstance(repo, RepoSpec):
        raise InputError("repo must name a GitHub repository")
    resolved = _resolved_config(configurable)
    validate_models(resolved.model, resolved.review_model)
    skills = skills_dir()
    verify_manifest(skills)
    data_root = _data_root()
    workspaces = data_root / "workspaces"
    runner = SubprocessRunner()
    git = prepare_checkout(
        repo,
        cache_root=workspaces,
        repo_path=resolved.repo_path,
        runner=runner,
    )
    session_id = str(
        configurable.get("thread_id") or f"{repo.slug}:{configurable['issue_url']}"
    )
    verify = resolve_verify_command(resolved.verify_command, git.repo_dir)
    families = detect_families(git.repo_dir, verify.argv)
    allowed_commands = resolve_allowed_commands(
        resolved, families, verify.argv, verify.setup_argv
    )
    resolved = resolved.model_copy(update={"allowed_commands": allowed_commands})
    return Services(
        config=resolved,
        github=GitHub(repo.slug),
        git=git,
        agents=DeepAgentBackend(
            resolved,
            skills_dir=skills,
            runner=runner,
            session_id=session_id,
        ),
        verify=verify,
        worktree_root=workspaces / f"{repo.owner}__{repo.name}",
        claim_store=ClaimStore(data_root / "claims"),
        runner=runner,
    )


def _resolved_config(configurable: Mapping[str, Any]) -> ResolvedConfig:
    value = configurable["config"]
    if isinstance(value, ResolvedConfig):
        return value
    repo_config = RepoConfig.model_validate(value)
    global_value = configurable["global_config"]
    global_config = (
        global_value
        if isinstance(global_value, GlobalConfig)
        else GlobalConfig.model_validate(global_value)
    )
    return resolve_config(
        global_config=global_config,
        repo_config=repo_config,
        env=os.environ,
    )


def _data_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base) if base else Path.home() / ".local" / "share"
    return root / "super-bee"
