# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Default logging keeps phase lines and drops third-party HTTP noise."""

from __future__ import annotations

import logging

from super_bee.cli import _configure_logging
from super_bee.graph import _logged


def test_configure_logging_keeps_phase_logs_and_suppresses_http():
    _configure_logging()

    assert logging.getLogger("super_bee").getEffectiveLevel() == logging.INFO
    for name in ("httpx", "httpcore", "openai", "urllib3"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING


def test_logged_phase_emits_start_and_done(caplog):
    node = _logged("brainstorm", lambda state: {"outcome": None})

    with caplog.at_level(logging.INFO, logger="super_bee"):
        result = node({"issue": {"number": 7}})

    assert result == {"outcome": None}
    assert "issue=7 phase=brainstorm start" in caplog.text
    assert "issue=7 phase=brainstorm done" in caplog.text


def test_logged_phase_emits_error(caplog):
    node = _logged("design", lambda state: {"error": "boom"})

    with caplog.at_level(logging.INFO, logger="super_bee"):
        node({"issue": {"number": 7}})

    assert "issue=7 phase=design done error=boom" in caplog.text
