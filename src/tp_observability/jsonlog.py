"""Structured JSON and human-readable logging shared across TensorPlay services.

Logger names and the record field key (``_tp_fields``) are service-independent
across ``megaInfer``, ``megaTrain``, and ``megaRL``. Log fields are merged with
the active OpenTelemetry trace context when the optional extra is configured,
so JSON logs, OTLP traces, and Prometheus metrics correlate on the same run.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
import re
import sys
from typing import Any

_FIELDS_KEY = "_tp_fields"
_LEVEL_COLORS = {
    "debug": "\033[37m",
    "info": "\033[32m",
    "warning": "\033[33m",
    "error": "\033[31m",
    "critical": "\033[35m",
}
_GREY = "\033[90m"
_RESET = "\033[0m"
_PLAIN_FIELD = re.compile(r"^[A-Za-z0-9._/@:-]+$")


class JsonLogFormatter(logging.Formatter):
    """One-line JSON logs for cold-start and failure paths."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(
                record.created,
                tz=timezone.utc,
            ).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": record.getMessage(),
            "pid": os.getpid(),
        }
        fields = getattr(record, _FIELDS_KEY, None)
        if isinstance(fields, dict):
            payload.update(fields)
        if record.exc_info is not None:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
            default=str,
        )


class HumanLogFormatter(logging.Formatter):
    """vLLM-style one-line logs for terminals: LEVEL MM-DD HH:MM:SS [file:line].

    Structured fields stay attached as ``key=value`` so the same event is
    readable on screen and machine-parsable in the JSON format. The Rust
    mirror lives in ``tensorplay_observability::humanlog``.
    """

    def __init__(self, *, color: bool = False) -> None:
        super().__init__()
        self.color = color

    @staticmethod
    def _field_text(value: object) -> str:
        if isinstance(value, str) and _PLAIN_FIELD.fullmatch(value):
            return value
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)

    def format(self, record: logging.LogRecord) -> str:
        level = record.levelname.lower()
        stamp = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime(
            "%m-%d %H:%M:%S"
        )
        location = (
            f"{record.filename}:{record.lineno}"
            if record.lineno
            else record.name
        )
        if self.color:
            level_text = f"{_LEVEL_COLORS.get(level, _GREY)}{level}{_RESET}"
            stamp_text = f"{_GREY}{stamp}{_RESET}"
        else:
            level_text = level
            stamp_text = stamp
        fields = getattr(record, _FIELDS_KEY, None)
        extra = ""
        if isinstance(fields, dict):
            extra = "".join(
                f" {key}={self._field_text(fields[key])}" for key in sorted(fields)
            )
        return f"{level_text} {stamp_text} [{location}] {record.getMessage()}{extra}"


def _log_format(requested: str) -> str:
    selected = os.getenv("TP_OBS_LOG_FORMAT", requested)
    if selected in {"human", "json"}:
        return selected
    return "human" if sys.stderr.isatty() else "json"


def _log_color(requested: str, *, human: bool) -> bool:
    selected = os.getenv("TP_OBS_LOG_COLOR", requested)
    if selected == "always":
        return human
    if selected == "never":
        return False
    return human and sys.stderr.isatty()


def configure_logging(
    level: str = "INFO",
    *,
    service: str = "tp",
    format: str = "auto",
    color: str = "auto",
) -> None:
    """Configure a service-owned logger without mutating the root logger.

    ``format`` / ``color`` accept ``auto``, ``human``/``always`` and
    ``json``/``never``; ``auto`` picks human output only for a TTY, so redirected
    logs keep the JSON envelope. ``TP_OBS_LOG_FORMAT`` / ``TP_OBS_LOG_COLOR``
    override both.
    """

    logger = logging.getLogger(service)
    if not any(
        getattr(handler, "_tp_json", False)
        for handler in logger.handlers
    ):
        human = _log_format(format) == "human"
        formatter: logging.Formatter = (
            HumanLogFormatter(color=_log_color(color, human=human))
            if human
            else JsonLogFormatter()
        )
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(formatter)
        handler._tp_json = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
    logger.setLevel(level.upper())
    logger.propagate = False


def log_event(
    logger: logging.Logger,
    level: int,
    event: str,
    **fields: object,
) -> None:
    merged = dict(fields)
    try:
        from .otel import get_current_trace_fields

        merged.update(get_current_trace_fields())
    except Exception:  # pragma: no cover - optional dependency
        pass
    logger.log(level, event, extra={_FIELDS_KEY: merged})


# Latency histogram boundaries (milliseconds). The Rust Prometheus renderer
# treats the integer keys of a `*_histogram` counter as cumulative `le`
# buckets, so these become real Prometheus histogram series.
LATENCY_BUCKETS_MS: tuple[int, ...] = (
    1, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 60000,
)


def observe_latency(histogram: dict[int, int], milliseconds: float) -> None:
    """Bucket one latency observation into the first boundary containing it.

    ``histogram`` is the raw ``Counter``/dict keyed by bucket boundary. Values
    beyond the largest boundary are folded into it so the histogram `_count`
    stays equal to the number of observations.
    """

    for boundary in LATENCY_BUCKETS_MS:
        if milliseconds <= boundary:
            histogram[boundary] = histogram.get(boundary, 0) + 1
            return
    last = LATENCY_BUCKETS_MS[-1]
    histogram[last] = histogram.get(last, 0) + 1


def labeled_sample(
    value: int | float,
    metric_type: str = "counter",
    **labels: object,
) -> dict[str, object]:
    """Build a Prometheus sample with native labels.

    Pass a list of these under a snapshot key to emit multiple samples of one
    metric distinguished by label sets (e.g. HTTP status codes by route).
    """

    return {
        "__value__": value,
        "__type__": metric_type,
        "__labels__": dict(labels),
    }


def histogram_totals(
    buckets: dict[int, int],
    *,
    total_sum: float | None = None,
    total_count: int | None = None,
) -> dict[str, int | float]:
    """Attach exact observation totals to a Prometheus histogram snapshot."""

    result: dict[str, int | float] = dict(buckets)
    if total_sum is not None:
        result["__sum__"] = total_sum
    if total_count is not None:
        result["__count__"] = total_count
    return result


__all__ = [
    "HumanLogFormatter",
    "JsonLogFormatter",
    "configure_logging",
    "log_event",
    "LATENCY_BUCKETS_MS",
    "observe_latency",
    "labeled_sample",
    "histogram_totals",
]
