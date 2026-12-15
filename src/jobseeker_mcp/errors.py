"""Typed tool errors with stable, machine-readable codes."""

from __future__ import annotations


class McpToolError(Exception):
    """An expected, explainable failure returned to the MCP host.

    Messages must never echo resume full text, interview answers, full
    addresses or raw personal data.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


# Stable error codes used across tools.
WORKSPACE_NOT_INITIALIZED = "WORKSPACE_NOT_INITIALIZED"
WORKSPACE_BUSY = "WORKSPACE_BUSY"
CONFLICT = "CONFLICT"
NOT_FOUND = "NOT_FOUND"
VALIDATION_ERROR = "VALIDATION_ERROR"
UNSUPPORTED = "UNSUPPORTED"
