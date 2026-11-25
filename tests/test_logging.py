"""Phase logging is on by default and does not change node results."""

from __future__ import annotations

import logging

from coder_bee.graph import _logged


def test_logged_phase_emits_start_and_done(caplog):
    node = _logged("brainstorm", lambda state: {"outcome": None})

    with caplog.at_level(logging.INFO, logger="coder_bee"):
        result = node({"issue": {"number": 7}})

    assert result == {"outcome": None}
    assert "issue=7 phase=brainstorm start" in caplog.text
    assert "issue=7 phase=brainstorm done" in caplog.text


def test_logged_phase_emits_error(caplog):
    node = _logged("design", lambda state: {"error": "boom"})

    with caplog.at_level(logging.INFO, logger="coder_bee"):
        node({"issue": {"number": 7}})

    assert "issue=7 phase=design done error=boom" in caplog.text
