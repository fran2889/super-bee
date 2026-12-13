# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for bounded batch execution across issues."""

from __future__ import annotations

import threading
import time

import pytest

from super_bee.batch import IssueResult, run_batch

REPO = "acme/widgets"


def test_batch_never_exceeds_workers():
    active, peak, lock = 0, 0, threading.Lock()

    def process(n):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return IssueResult(n, "pr", "u", None)

    results = run_batch([1, 2, 3, 4], workers=2, process=process)

    assert peak == 2
    assert [result.number for result in results] == [1, 2, 3, 4]


def test_batch_continues_after_failure():
    def process(n):
        return IssueResult(
            n,
            "failed" if n == 1 else "pr",
            None,
            "boom" if n == 1 else None,
        )

    results = run_batch([1, 2], workers=2, process=process)

    assert [result.outcome for result in results] == ["failed", "pr"]


def test_batch_preserves_input_order_even_when_work_finishes_out_of_order():
    def process(n):
        time.sleep(0.01 * (4 - n))
        return IssueResult(n, "pr", f"https://example.test/{n}", None)

    results = run_batch([1, 2, 3], workers=3, process=process)

    assert [result.number for result in results] == [1, 2, 3]


def test_batch_turns_an_unexpected_exception_into_a_failed_result():
    def process(n):
        raise RuntimeError("boom")

    results = run_batch([7], workers=1, process=process)

    assert len(results) == 1
    assert results[0].number == 7
    assert results[0].outcome == "failed"
    assert results[0].error is not None
    assert "RuntimeError: boom" in results[0].error


def test_batch_with_no_issues_returns_nothing():
    assert (
        run_batch([], workers=2, process=lambda n: IssueResult(n, "pr", None, None))
        == []
    )


def test_batch_stops_submitting_new_issues_after_the_stop_event():
    stop = threading.Event()
    started: list[int] = []

    def process(n):
        started.append(n)
        stop.set()
        return IssueResult(n, "pr", None, None)

    results = run_batch([1, 2, 3], workers=1, process=process, stop=stop)

    assert started == [1]
    assert [result.number for result in results] == [1]


def test_batch_rejects_a_non_positive_worker_count():
    with pytest.raises(ValueError, match="workers"):
        run_batch([1], workers=0, process=lambda n: IssueResult(n, "pr", None, None))
