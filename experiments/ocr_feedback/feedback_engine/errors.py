"""Error codes, exit codes and the JSON envelope (T1_架构设计.md §5)."""

from __future__ import annotations

API = "ocr-feedback/v1"

# Error code -> process exit code (T1 §5.3).
CODE_EXIT = {
    # 0: success (handled by caller)
    # 2: bad CLI usage
    "USAGE": 2,
    # 3: resource not found
    "RECORD_NOT_FOUND": 3,
    "BATCH_NOT_FOUND": 3,
    "CANDIDATE_NOT_FOUND": 3,
    # 4: state / validation conflict
    "RECORD_ALREADY_DECIDED": 4,
    "INVALID_STATE_TRANSITION": 4,
    "RECORD_PAYLOAD_CONFLICT": 4,
    "VALIDATION_ERROR": 4,
    "SCHEMA_VERSION_MISMATCH": 4,
    "IMMUTABLE_FIELD": 4,
    "APPEND_ONLY": 4,
    "INVALID_STATUS_TRANSITION": 4,
    # 5: image / filesystem / path safety
    "IMAGE_NOT_FOUND": 5,
    "IMAGE_CHANGED": 5,
    "PATH_OUTSIDE_ROOT": 5,
    "IO_ERROR": 5,
    "ROOT_NOT_FOUND": 5,
    # 1: internal / storage
    "INTERNAL": 1,
    "DB_ERROR": 1,
}


class FeedbackError(Exception):
    """A structured error that maps to the JSON error envelope and exit code."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.exit_code = CODE_EXIT.get(code, 1)


def ok_envelope(data: dict, idempotent: bool | None = None, warnings: list | None = None) -> dict:
    meta = {"api": API}
    if idempotent is not None:
        meta["idempotent"] = bool(idempotent)
    if warnings:
        meta["warnings"] = warnings
    return {"ok": True, "data": data, "meta": meta}


def error_envelope(err: FeedbackError) -> dict:
    return {
        "ok": False,
        "error": {
            "code": err.code,
            "message": err.message,
            "details": err.details,
        },
        "meta": {"api": API},
    }
