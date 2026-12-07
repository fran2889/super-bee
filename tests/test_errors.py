# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

from super_bee.errors import InputError, RunFailure, SuperBeeError


def test_input_error_is_a_super_bee_error():
    assert issubclass(InputError, SuperBeeError)


def test_run_failure_carries_stage_and_detail():
    exc = RunFailure("execute", "boom")
    assert isinstance(exc, SuperBeeError)
    assert exc.stage == "execute"
    assert exc.detail == "boom"
    assert "execute" in str(exc)
    assert "boom" in str(exc)
