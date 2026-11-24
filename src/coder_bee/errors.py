"""Exception types shared across coder-bee."""


class CoderBeeError(Exception):
    """Base class for all coder-bee errors."""


class InputError(CoderBeeError):
    """Raised when the user supplied invalid input."""


class RunFailure(CoderBeeError):
    """Raised when a workflow stage fails.

    ``stage`` identifies the workflow stage that failed and ``detail``
    carries human-readable context about the failure.
    """

    def __init__(self, stage: str, detail: str):
        self.stage = stage
        self.detail = detail
        super().__init__(f"{stage}: {detail}")
