"""
Which web request is running right now, so that every LLM call and portal
step can be tied to it. Context variables follow the request into worker
threads started with contextvars.copy_context() (see run_in_context).

/ops reads these rows. They hold metadata only: never message text,
document text or field values.
"""

import contextvars
import time
from typing import Callable, Optional

from sqlmodel import Session

from app.db import PortalStep, get_engine

trace_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("trace_id", default=None)
submission_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("submission_id", default=None)


def run_in_context(fn: Callable) -> Callable:
    """Wrap fn so it runs with the caller's trace and submission ids, even in another thread."""
    ctx = contextvars.copy_context()
    # A context can be entered by one thread at a time, so each call gets its own copy.
    return lambda *args, **kwargs: ctx.copy().run(fn, *args, **kwargs)


def log_portal_step(carrier: str, step: str, started: float, attempts: int = 1,
                    ok: bool = True, error: Optional[str] = None) -> None:
    """Record one step the submission agent took on a portal. started = time.perf_counter()."""
    with Session(get_engine()) as db:
        db.add(PortalStep(trace_id=trace_id.get(), submission_id=submission_id.get(), carrier=carrier,
                          step=step, ms=round((time.perf_counter() - started) * 1000),
                          attempts=attempts, ok=ok, error=(error or None) and error[:300]))
        db.commit()
