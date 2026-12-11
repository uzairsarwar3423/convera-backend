"""Canonical error hierarchy separating permanent failures from transient retries."""

from __future__ import annotations


class EngineError(Exception):
    """Base error for Convera Python processing engine."""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable


class PermanentJobError(EngineError):
    """Deterministic failure (invalid file, encrypted PDF, unsupported tool) that must NOT retry."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, retryable=False)


class TransientJobError(EngineError):
    """Temporary infrastructure/network failure eligible for BullMQ retry with backoff."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code=code, message=message, retryable=True)
