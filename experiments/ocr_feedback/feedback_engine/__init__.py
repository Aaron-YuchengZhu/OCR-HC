"""OCR-HC Feedback Engine (T2 minimal module).

Stdlib-only implementation of the T1 design:
- evidence ingest (ocr_evidence/v1) with idempotency
- review queue / decisions / append-only history
- export, backup and restore

CLI entry point: ``python -m feedback_engine.cli ...`` (see cli.py).
"""

from .errors import API, FeedbackError

__all__ = ["API", "FeedbackError"]
__version__ = "0.1.0"
