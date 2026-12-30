# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""The super-bee command line and its per-invocation orchestration.

The CLI is deliberately thin: it parses one target, resolves configuration and the
verification command, takes the repository lock, and hands each issue to its own graph
run. Concurrency lives in :mod:`super_bee.batch`; cleanup and recovery of stale claims
live in :mod:`super_bee.recovery`.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import tempfile
import threading
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import find_dotenv, load_dotenv
from langgraph.checkpoint.sqlite import SqliteSaver

from super_bee import __version__
from super_bee.agents import DeepAgentBackend
from super_bee.batch import IssueResult, run_batch
from super_bee.claims import ClaimError, ClaimSource, ClaimStore
from super_bee.commands import CommandRunner, SubprocessRunner
from super_bee.config import (
    ConfigError,
    GlobalConfig,
    RepoConfig,
    ResolvedConfig,
    load_global,
    load_repo,
    load_repo_text,
    resolve_allowed_commands,
    resolve_config,
)
from super_bee.errors import InputError, SuperBeeError
from super_bee.github import GitHub, IssueSummary
from super_bee.gitops import Git, RepoPathError, prepare_checkout
from super_bee.graph import build_graph
from super_bee.models import validate_models
from super_bee.recovery import (
    LockHeld,
    cleanup_issue,
    reconcile,
    repo_lock,
    sidecar_is_published,
)
from super_bee.services import Services
from super_bee.skills import skills_dir, verify_manifest
from super_bee.state import initial_state
from super_bee.targets import IssueSpec, RepoSpec, Target, parse_target
from super_bee.tools import CommandPolicy
from super_bee.verify import (
    VerifyCommand,
    VerifyError,
    detect_families,
    resolve_verify_command,
)

_SUPER_BEE_DIR = "super-bee"
_DETECTION_FILES = (
    "uv.lock",
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "conftest.py",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "Makefile",
    "gradlew",
    "build.gradle",
    "build.gradle.kts",
    "mvnw",
    "pom.xml",
)


@dataclass(frozen=True, slots=True)
class _Resolution:
    """Everything resolved before any work is attempted."""

    target: Target
    repo: RepoSpec
    config: ResolvedConfig
    verify: VerifyCommand
    checkout: Git
    runner: CommandRunner
    data_root: Path


def run(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return its exit code.

    Exit codes: ``0`` for success, ``1`` when any issue failed or was partial,
    ``2`` for invalid input or configuration (including an unresolvable verify
    command or unusable ``repo_path``) or a held repository lock, and
    ``130``/``143`` after a handled SIGINT/SIGTERM.
    """
    _load_environment()
    _configure_logging()
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    if args.version:
        print(f"super-bee {__version__}")
        return 0
    if args.target is None:
        parser.print_usage(sys.stderr)
        _report(InputError("a target is required"))
        return 2

    try:
        target = parse_target(args.target)
    except ValueError as exc:
        _report(exc)
        return 2
    repo = target.repo if isinstance(target, IssueSpec) else target

    # Fail once, before any lock, checkout, or GitHub write, when the installed
    # skill tree is incomplete or corrupt. Queue mode must not turn one broken
    # installation into a failure per issue.
    try:
        verify_manifest(skills_dir())
    except SuperBeeError as exc:
        _report(exc)
        return 1

    if args.dry_run:
        try:
            resolution = _resolve(args, target)
        except (ValueError, SuperBeeError) as exc:
            _report(exc)
            return 2
        _print_resolution(resolution)
        if isinstance(target, RepoSpec):
            _print_dry_run_ready(resolution)
        return 0

    data_root = _data_root()
    try:
        # The lock covers checkout, config resolution, verify detection, work,
        # and cleanup: a second invocation cannot race the cache or labels.
        with repo_lock(data_root / "locks", repo.slug):
            resolution = _resolve(args, target)
            _print_verify_command(resolution)
            with _signal_handlers() as (stop, received):
                code = _run(resolution, stop)
    except LockHeld as exc:
        _report(exc)
        return 2
    except (InputError, ConfigError, VerifyError, RepoPathError) as exc:
        _report(exc)
        return 2
    except (ValueError, SuperBeeError) as exc:
        _report(exc)
        return 1
    except OSError as exc:
        _report(exc)
        return 1

    if received:
        return 130 if signal.SIGINT in received else 143
    return code


def main() -> int:
    """Console-script entry point."""
    return run()


def build_services(
    target: IssueSpec | RepoSpec,
    config: ResolvedConfig,
    verify: VerifyCommand,
    *,
    repo_dir: Path | None = None,
    runner: CommandRunner | None = None,
    data_root: Path | None = None,
) -> Services:
    """Build one issue's collaborators over a shared base checkout.

    Each call creates a fresh :class:`~super_bee.gitops.Git`, so worktrees are never
    shared between concurrent issue runs. ``repo_dir`` is the base checkout the CLI
    prepared once; when omitted it is prepared here.
    """
    repo = target.repo if isinstance(target, IssueSpec) else target
    command_runner = runner or SubprocessRunner()
    root = data_root or _data_root()
    workspaces = root / "workspaces"
    skills = skills_dir()
    verify_manifest(skills)

    if repo_dir is None:
        checkout = prepare_checkout(
            repo,
            cache_root=workspaces,
            repo_path=config.repo_path,
            runner=command_runner,
        )
        repo_dir = checkout.repo_dir

    session_id = (
        f"{repo.slug}:{target.number}" if isinstance(target, IssueSpec) else repo.slug
    )
    return Services(
        config=config,
        github=GitHub(repo.slug),
        git=Git(Path(repo_dir), command_runner),
        agents=DeepAgentBackend(
            config,
            skills_dir=skills,
            runner=command_runner,
            session_id=session_id,
        ),
        verify=verify,
        worktree_root=workspaces / f"{repo.owner}__{repo.name}",
        claim_store=ClaimStore(root / "claims"),
        runner=command_runner,
    )


def _configure_logging() -> None:
    """Log super-bee phase transitions without third-party HTTP noise."""
    logging.basicConfig(
        level=logging.WARNING,
        format="%(asctime)s %(levelname)s super-bee %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("super_bee").setLevel(logging.INFO)
    for noisy in ("httpx", "httpcore", "openai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _load_environment() -> None:
    """Load ``.env`` from the working directory or its parents.

    Existing exported variables win: a value in the process environment is
    never replaced by a value from the file.
    """
    load_dotenv(find_dotenv(usecwd=True), override=False)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="super-bee",
        description=(
            "Turn one GitHub issue, or every ready issue in a repository, "
            "into a reviewed pull request."
        ),
    )
    parser.add_argument(
        "target",
        nargs="?",
        metavar="TARGET",
        help="an issue URL or a repository (owner/name, HTTPS, or SSH)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        choices=range(1, 9),
        default=None,
        metavar="N",
        help="concurrent issues in repository mode (1..8; ignored for one issue)",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        help="repo config file (default: .super-bee.yml in the base checkout)",
    )
    parser.add_argument(
        "--global-config",
        metavar="PATH",
        help="global config file (default: $XDG_CONFIG_HOME/super-bee/config.yml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="resolve and print the run without locking, labeling, or creating worktrees",
    )
    parser.add_argument(
        "--version", action="store_true", help="print the version and exit"
    )
    return parser


def _resolve(args: argparse.Namespace, target: Target) -> _Resolution:
    repo = target.repo if isinstance(target, IssueSpec) else target
    runner = SubprocessRunner()
    data_root = _data_root()

    global_path, global_required = _global_config_path(args.global_config)
    if global_required or global_path.is_file():
        global_config = load_global(global_path)
        global_config_path: Path | None = global_path
    else:
        global_config = GlobalConfig()
        global_config_path = None

    explicit_repo_path = _configured_path(args.config, "SUPER_BEE_CONFIG")
    repo_config: RepoConfig | None = None
    repo_config_path: Path | None = None
    if explicit_repo_path is not None:
        repo_config = load_repo(explicit_repo_path)
        repo_config_path = explicit_repo_path

    checkout = _base_checkout(
        repo,
        repo_config,
        runner,
        data_root,
        allow_dirty=args.dry_run,
    )

    base_branch = (
        repo_config.base_branch if repo_config is not None else None
    ) or global_config.base_branch
    base_sha = checkout.resolve_base(base_branch)

    if repo_config is None:
        candidate = checkout.repo_dir / ".super-bee.yml"
        repo_config = RepoConfig()
        # A repo file may itself move the base branch; re-read it at the new
        # base once so config and detection both describe the final commit.
        for _ in range(2):
            text = checkout.show_file(base_sha, ".super-bee.yml")
            if text is None:
                break
            source = f"{repo.slug}@{base_branch}:.super-bee.yml"
            repo_config = load_repo_text(text, source)
            repo_config_path = candidate
            configured_base = repo_config.base_branch or global_config.base_branch
            if configured_base == base_branch:
                break
            base_branch = configured_base
            base_sha = checkout.resolve_base(base_branch)

    config = resolve_config(
        global_config=global_config,
        repo_config=repo_config,
        env=os.environ,
        cli_workers=args.workers,
        global_config_path=global_config_path,
        repo_config_path=repo_config_path,
    )
    validate_models(config.model, config.review_model)
    with _detection_root(checkout, base_sha) as detection_root:
        verify = resolve_verify_command(
            repo_config.verify_command,
            detection_root,
        )
        families = detect_families(detection_root, verify.argv)
        allowed_commands = resolve_allowed_commands(
            config, families, verify.argv, verify.setup_argv
        )
    policy = CommandPolicy.from_commands(allowed_commands)
    policy.validate(verify.argv)
    if verify.setup is not None:
        policy.validate(verify.setup.argv)
    config = config.model_copy(update={"allowed_commands": allowed_commands})

    return _Resolution(
        target=target,
        repo=repo,
        config=config,
        verify=verify,
        checkout=checkout,
        runner=runner,
        data_root=data_root,
    )


@contextmanager
def _detection_root(checkout: Git, base_sha: str) -> Generator[Path]:
    """Materialize the base commit's verify-detection inputs in a temp directory.

    Detection must read the branch that will actually be checked out, not a stale
    working tree. Only the small set of files detection inspects is copied out of the
    git object store.
    """
    with tempfile.TemporaryDirectory(prefix="super-bee-detect-") as directory:
        root = Path(directory)
        for name in _DETECTION_FILES:
            text = checkout.show_file(base_sha, name)
            if text is None:
                continue
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        yield root


def _base_checkout(
    repo: RepoSpec,
    repo_config: RepoConfig | None,
    runner: CommandRunner,
    data_root: Path,
    *,
    allow_dirty: bool,
) -> Git:
    """Prepare the base checkout, relaxing cleanliness for a read-only dry run.

    A mutating run refuses a dirty ``repo_path``; ``--dry-run`` only reads the config
    and detection inputs, so it accepts an in-progress checkout.
    """
    repo_path = repo_config.repo_path if repo_config is not None else None
    if allow_dirty and repo_path is not None:
        repo_dir = Path(repo_path).expanduser()
        if not repo_dir.exists():
            raise RepoPathError(f"repo_path {repo_dir} does not exist")
        if not (repo_dir / ".git").exists():
            raise RepoPathError(f"repo_path {repo_dir} is not a git repository")
        return Git(repo_dir, runner)
    return prepare_checkout(
        repo,
        cache_root=data_root / "workspaces",
        repo_path=repo_path,
        runner=runner,
    )


def _run(resolution: _Resolution, stop: threading.Event) -> int:
    if isinstance(resolution.target, IssueSpec):
        return _run_issue(resolution, stop)
    return _run_repository(resolution, stop)


@contextmanager
def _prepared_repository(
    resolution: _Resolution,
) -> Generator[tuple[GitHub, ClaimStore]]:
    """Reconcile stale claims and ensure labels while the lock is already held."""
    github = GitHub(resolution.repo.slug)
    claims = ClaimStore(resolution.data_root / "claims")
    reconcile(
        github=github,
        git=resolution.checkout,
        claims=claims,
        labels=resolution.config.labels,
    )
    github.ensure_labels(resolution.config.labels)
    yield github, claims


def _run_issue(resolution: _Resolution, stop: threading.Event) -> int:
    target = resolution.target
    assert isinstance(target, IssueSpec)

    with _prepared_repository(resolution) as (github, claims):
        with _checkpointer(resolution.data_root) as checkpointer:
            services = build_services(
                target,
                resolution.config,
                resolution.verify,
                repo_dir=resolution.checkout.repo_dir,
                runner=resolution.runner,
                data_root=resolution.data_root,
            )
            graph = build_graph(services, checkpointer)
            result = _invoke(graph, target, "explicit", checkpointer)

        if stop.is_set():
            _cleanup_remaining(resolution, github, claims, [target.number])
        _print_single_result(result)
        return _exit_code([result])


def _run_repository(resolution: _Resolution, stop: threading.Event) -> int:
    with _prepared_repository(resolution) as (github, claims):
        summaries = github.list_ready(resolution.config.labels.ready)
        if not summaries:
            _print_summary([])
            return 0

        by_number = {summary.number: summary for summary in summaries}
        numbers = [summary.number for summary in summaries]
        with _checkpointer(resolution.data_root) as checkpointer:

            def process(number: int) -> IssueResult:
                issue = _issue_spec(resolution.repo, by_number[number])
                services = build_services(
                    issue,
                    resolution.config,
                    resolution.verify,
                    repo_dir=resolution.checkout.repo_dir,
                    runner=resolution.runner,
                    data_root=resolution.data_root,
                )
                graph = build_graph(services, checkpointer)
                return _invoke(graph, issue, "queue", checkpointer)

            results = run_batch(
                numbers,
                workers=resolution.config.workers,
                process=process,
                stop=stop,
            )

        if stop.is_set():
            _cleanup_remaining(resolution, github, claims, numbers)
        _print_repository_results(results, resolution.repo)
        return _exit_code(results)


def _invoke(
    graph: Any,
    issue: IssueSpec,
    claim_source: ClaimSource,
    checkpointer: Any,
) -> IssueResult:
    """Invoke one graph run from a fresh checkpoint thread.

    super-bee v1 does not resume: the thread from an earlier invocation is
    deleted before starting, so old channels such as ``worktree_base_sha``
    cannot merge into this run. The model ``session_id`` stays stable per issue.
    """
    thread_id = _thread_id(issue)
    _reset_checkpoint_thread(checkpointer, thread_id)
    state = initial_state(
        issue.url,
        issue.repo.slug,
        claim_source,
        thread_id=thread_id,
    )
    config = {"configurable": {"thread_id": thread_id}}
    try:
        result = graph.invoke(state, config) or {}
    except InputError as exc:
        return IssueResult(issue.number, "invalid", issue.url, str(exc))
    except Exception as exc:  # noqa: BLE001 - one issue must not stop the batch
        return IssueResult(
            issue.number,
            "failed",
            None,
            f"{type(exc).__name__}: {exc}",
        )

    outcome = str(result.get("outcome") or "failed")
    if outcome == "needs_input":
        url = result.get("comment_url")
    elif outcome in ("pr", "partial"):
        url = result.get("pr_url")
    else:
        url = None
    error = result.get("error")
    if outcome == "failed" and not error:
        error = "run produced no error detail"
    return IssueResult(issue.number, outcome, url, error)


def _cleanup_remaining(
    resolution: _Resolution,
    github: GitHub,
    claims: ClaimStore,
    numbers: Sequence[int],
) -> None:
    """Clean up issues whose claim sidecar survived an interrupt.

    Cleanup uses the shared base checkout: it removes only worktrees git has
    registered, so an unrelated directory is never touched.
    """
    for number in numbers:
        try:
            claim = claims.read(resolution.repo.slug, number)
        except ClaimError:
            claim = None
        if claim is None:
            continue
        try:
            cleanup_issue(
                github,
                resolution.checkout,
                resolution.config.labels,
                number,
                claim,
                requeue=claim.source == "queue",
            )
            if sidecar_is_published(github, claim):
                continue
            claims.remove(resolution.repo.slug, number)
        except SuperBeeError:
            continue


def _thread_id(issue: IssueSpec) -> str:
    return f"{issue.repo.slug}:{issue.number}"


def _reset_checkpoint_thread(checkpointer: Any, thread_id: str) -> None:
    """Delete an earlier run's checkpoints for ``thread_id`` when supported.

    ``SqliteSaver`` (and the other LangGraph savers shipped with the installed version)
    implement ``delete_thread``. A lightweight test double without it simply starts from
    a clean thread.
    """
    delete = getattr(checkpointer, "delete_thread", None)
    if delete is not None:
        delete(thread_id)


def _issue_spec(repo: RepoSpec, summary: IssueSummary) -> IssueSpec:
    url = summary.url or f"https://github.com/{repo.slug}/issues/{summary.number}"
    return IssueSpec(repo=repo, number=summary.number, url=url)


def _exit_code(results: Sequence[IssueResult]) -> int:
    outcomes = {result.outcome for result in results}
    if "invalid" in outcomes:
        return 2
    if outcomes.intersection({"failed", "partial"}):
        return 1
    return 0


def _print_resolution(resolution: _Resolution) -> None:
    if isinstance(resolution.target, IssueSpec):
        print(f"issue={resolution.repo.slug}#{resolution.target.number}")
        print("mode=issue")
    else:
        print(f"target={resolution.repo.slug}")
        print("mode=repository")
    print(f"repo={resolution.repo.clone_url}")
    print(f"agent={resolution.config.agent_name or '(none)'}")
    print(f"model={resolution.config.model}")
    print(f"base_branch={resolution.config.base_branch}")
    _print_verify_command(resolution)
    if isinstance(resolution.target, IssueSpec):
        print(f"workers={resolution.config.workers} (ignored for a single issue)")
    else:
        print(f"workers={resolution.config.workers}")
    print(f"global_config={_display_path(resolution.config.global_config_path)}")
    print(f"repo_config={_display_path(resolution.config.repo_config_path)}")
    print("dry_run=true")


def _print_verify_command(resolution: _Resolution) -> None:
    """Report the gate every real run uses before any work starts."""
    print(f"verify_command={resolution.verify.command} ({resolution.verify.source})")
    if resolution.verify.setup is not None:
        print(f"setup_command={resolution.verify.setup.command}")


def _print_dry_run_ready(resolution: _Resolution) -> None:
    """List the ready issues a repository run would process, read-only."""
    github = GitHub(resolution.repo.slug)
    try:
        summaries = github.list_ready(resolution.config.labels.ready)
    except (SuperBeeError, OSError) as exc:
        print(f"ready_issues=unavailable reason={exc}")
        return
    for summary in summaries:
        print(
            f"ready_issue={resolution.repo.slug}#{summary.number} title={summary.title}"
        )
    print(f"ready_count={len(summaries)}")


def _print_single_result(result: IssueResult) -> None:
    if result.outcome in ("pr", "needs_input"):
        print(f"outcome={result.outcome} url={result.url}")
    elif result.outcome == "partial":
        print(f"outcome=partial url={result.url} reason=decision log missing")
    else:
        print(f"outcome={result.outcome} reason={result.error}")


def _print_repository_results(results: Sequence[IssueResult], repo: RepoSpec) -> None:
    for result in results:
        line = f"issue={repo.slug}#{result.number} outcome={result.outcome}"
        if result.url:
            line += f" url={result.url}"
        if result.error:
            line += f" reason={result.error}"
        print(line)
    _print_summary(results)


def _print_summary(results: Sequence[IssueResult]) -> None:
    counts = {
        outcome: sum(1 for result in results if result.outcome == outcome)
        for outcome in ("pr", "needs_input", "failed", "partial", "invalid")
    }
    summary = (
        f"processed={len(results)} pr={counts['pr']} "
        f"needs_input={counts['needs_input']} failed={counts['failed']} "
        f"partial={counts['partial']}"
    )
    if counts["invalid"]:
        summary += f" invalid={counts['invalid']}"
    print(summary)


def _display_path(path: Path | None) -> str:
    return "(none)" if path is None else str(path)


@contextmanager
def _checkpointer(data_root: Path) -> Generator[Any]:
    path = data_root / "checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(path)) as saver:
        yield saver


@contextmanager
def _signal_handlers() -> Generator[tuple[threading.Event, list[int]]]:
    """Turn SIGINT/SIGTERM into a stop event while a batch is running."""
    stop = threading.Event()
    received: list[int] = []
    if threading.current_thread() is not threading.main_thread():
        yield stop, received
        return

    def handle(signum: int, _frame: Any) -> None:
        received.append(signum)
        stop.set()

    previous = {
        sig: signal.signal(sig, handle) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        yield stop, received
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def _global_config_path(flag: str | None) -> tuple[Path, bool]:
    if flag:
        return Path(flag).expanduser(), True
    env = os.environ.get("SUPER_BEE_GLOBAL_CONFIG")
    if env:
        return Path(env).expanduser(), True
    config_home = os.environ.get("XDG_CONFIG_HOME")
    root = Path(config_home).expanduser() if config_home else Path.home() / ".config"
    return root / _SUPER_BEE_DIR / "config.yml", False


def _configured_path(flag: str | None, env_key: str) -> Path | None:
    value = flag or os.environ.get(env_key)
    return Path(value).expanduser() if value else None


def _data_root() -> Path:
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / _SUPER_BEE_DIR


def _report(exc: BaseException) -> None:
    message = str(exc) or type(exc).__name__
    print(f"super-bee: {message}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
