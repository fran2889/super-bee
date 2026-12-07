# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

import sys
from pathlib import Path

from super_bee.commands import CommandError, CommandResult, SubprocessRunner


def test_runner_captures_stdout():
    r = SubprocessRunner().run([sys.executable, "-c", "print('ok')"])
    assert r.returncode == 0
    assert "ok" in r.stdout


def test_runner_raises_on_check_failure():
    try:
        SubprocessRunner().run([sys.executable, "-c", "raise SystemExit(3)"])
    except CommandError as exc:
        assert exc.result.returncode == 3
    else:
        raise AssertionError("expected CommandError")


def test_runner_does_not_raise_when_check_is_false():
    r = SubprocessRunner().run(
        [sys.executable, "-c", "raise SystemExit(3)"], check=False
    )
    assert r.returncode == 3


def test_runner_feeds_stdin():
    r = SubprocessRunner().run(
        [sys.executable, "-c", "import sys; print(sys.stdin.read().strip())"],
        input="hello",
    )
    assert r.stdout.strip() == "hello"


def test_runner_uses_cwd_and_env(tmp_path):
    r = SubprocessRunner().run(
        [
            sys.executable,
            "-c",
            "import os; print(os.getcwd()); print(os.environ['BEE'])",
        ],
        cwd=tmp_path,
        env={"BEE": "yes"},
    )
    lines = r.stdout.splitlines()
    assert Path(lines[0]) == tmp_path
    assert lines[1] == "yes"


def test_command_result_output_prefers_stdout():
    assert CommandResult(("x",), 0, "out", "err").output == "out"
    assert CommandResult(("x",), 0, "", "err").output == "err"
