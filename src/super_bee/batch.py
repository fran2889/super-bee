# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Bounded, failure-isolating execution of one issue per worker.

The graph is single-issue and sequential. This module only decides how many
issues run at once, keeps their results in input order, and stops handing out
new work when an interrupt asks it to.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

Process = Callable[[int], "IssueResult"]


@dataclass(frozen=True, slots=True)
class IssueResult:
    """The terminal result of one issue's graph run."""

    number: int
    outcome: str
    url: str | None = None
    error: str | None = None


def run_batch(
    issues: Sequence[int],
    *,
    workers: int,
    process: Process,
    stop: threading.Event | None = None,
) -> list[IssueResult]:
    """Process ``issues`` with at most ``workers`` concurrent calls.

    Results are returned in input order. A worker raising an exception is
    recorded as a ``failed`` result so the rest of the queue continues. When
    ``stop`` is set, no further issues are submitted; workers already running
    are allowed to finish.
    """
    if workers < 1:
        raise ValueError("workers must be at least 1")

    items = list(issues)
    results: dict[int, IssueResult] = {}
    if not items:
        return []

    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending: dict[Future[IssueResult], tuple[int, int]] = {}
        positions = iter(enumerate(items))

        def submit_next() -> bool:
            try:
                index, issue = next(positions)
            except StopIteration:
                return False
            pending[executor.submit(process, issue)] = (index, issue)
            return True

        def fill() -> None:
            while len(pending) < workers:
                if stop is not None and stop.is_set():
                    return
                if not submit_next():
                    return

        fill()
        while pending:
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in done:
                index, issue = pending.pop(future)
                results[index] = _result(future, issue)
            fill()

    return [results[index] for index in sorted(results)]


def _result(future: Future[IssueResult], issue: int) -> IssueResult:
    try:
        return future.result()
    except Exception as exc:  # noqa: BLE001 - one issue must not stop the batch
        return IssueResult(
            number=issue,
            outcome="failed",
            url=None,
            error=f"{type(exc).__name__}: {exc}",
        )
