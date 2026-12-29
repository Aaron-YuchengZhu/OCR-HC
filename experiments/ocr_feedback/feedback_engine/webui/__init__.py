"""Local Web UI for the OCR-HC feedback review queue.

Entry point::

    python -B -m feedback_engine.webui --root ../.. --port 8765

Only binds 127.0.0.1 (single local user, no auth). All decisions go through
``feedback_engine.review.decide`` (never direct SQLite writes), and crops +
``runs/corpus/manifest.csv`` are written by ``feedback_engine.corpus``.
"""

__all__ = ["create_server", "main"]


def __getattr__(name):
    """Load server helpers lazily so ``python -m ...webui.server`` is clean."""
    if name in __all__:
        from . import server

        return getattr(server, name)
    raise AttributeError(name)
