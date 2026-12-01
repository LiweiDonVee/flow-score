"""Errors with stable machine-readable codes for the CLI and API."""


class AnalysisError(Exception):
    """Base class for expected analysis failures."""

    code = "analysis_error"


class InputValidationError(AnalysisError):
    """The audio or analysis parameters do not satisfy the input contract."""

    code = "invalid_input"


class OutputValidationError(AnalysisError):
    """The generated result failed its output contract."""

    code = "invalid_output"
