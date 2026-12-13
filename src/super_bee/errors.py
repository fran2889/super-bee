# SPDX-FileCopyrightText: 2026 Fran
# SPDX-License-Identifier: GPL-3.0-only

"""Exception types shared across super-bee."""


class SuperBeeError(Exception):
    """Base class for all super-bee errors."""


class InputError(SuperBeeError):
    """Raised when the user supplied invalid input."""


class RunFailure(SuperBeeError):
    """Raised when a workflow stage fails.

    ``stage`` identifies the workflow stage that failed and ``detail``
    carries human-readable context about the failure.
    """

    def __init__(self, stage: str, detail: str):
        self.stage = stage
        self.detail = detail
        super().__init__(f"{stage}: {detail}")
