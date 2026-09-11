"""Historical series reader for the ``historial_sensores`` MCP tool (Phase 2).

Reads CSV files written by :mod:`plc_ai.data_gen` (columns ``tag,t,v``, ISO-8601
UTC timestamps) from the directory configured via ``HIST_DATA_DIR``, filters by
tag and time window, and optionally aggregates into hourly buckets.

Design notes:

- Every ``*.csv`` file inside the history directory is considered; the 7-day
  file produced by the generator and the committed 1-day example share the
  exact same layout, so they are interchangeable.
- Unknown tags yield an empty series (a real historian behaves the same way);
  a missing directory is a hard error so misconfiguration is loud.
- ``agg`` semantics: ``raw`` returns every sample; ``avg``/``min``/``max``
  bucket samples by UTC hour and emit one point per non-empty bucket.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

__all__ = ["AGGREGATIONS", "Point", "Serie", "load_series", "parse_iso8601"]

AGGREGATIONS: tuple[str, ...] = ("raw", "avg", "min", "max")
"""Supported ``agg`` values for :func:`load_series`."""


@dataclass(frozen=True, slots=True)
class Point:
    """One historical sample (timestamp + value)."""

    t: str
    """ISO-8601 UTC timestamp of the bucket/sample."""
    v: float
    """Value (raw sample or aggregation result)."""


@dataclass(frozen=True, slots=True)
class Serie:
    """One tag's time series."""

    tag: str
    points: tuple[Point, ...]


def parse_iso8601(value: str) -> datetime:
    """Parse an ISO-8601 timestamp, tolerating the trailing ``Z`` suffix."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def load_series(
    hist_dir: Path,
    tags: list[str],
    start: str | None = None,
    end: str | None = None,
    agg: str = "raw",
) -> list[Serie]:
    """Load and filter historical data for ``tags`` from ``hist_dir``.

    Args:
        hist_dir: directory containing ``tag,t,v`` CSV files (data_gen layout).
        tags: tag browse names to load (missing tags → empty series).
        start: inclusive window start as ISO-8601 (``None`` = unbounded).
        end: inclusive window end as ISO-8601 (``None`` = unbounded).
        agg: ``raw`` | ``avg`` | ``min`` | ``max`` (hourly buckets).

    Returns:
        One :class:`Serie` per requested tag, in request order.

    Raises:
        ValueError: if ``hist_dir`` does not exist/is empty, ``agg`` is
            unknown, or ``start``/``end`` are not parseable.
    """
    if agg not in AGGREGATIONS:
        raise ValueError(f"unknown agg {agg!r}; expected one of {AGGREGATIONS}")

    hist_path = Path(hist_dir)
    files = sorted(hist_path.glob("*.csv")) if hist_path.is_dir() else []
    if not files:
        raise ValueError(f"no historical data found in {hist_path}")

    start_dt = parse_iso8601(start) if start else None
    end_dt = parse_iso8601(end) if end else None

    raw: dict[str, list[tuple[datetime, float]]] = defaultdict(list)
    for file in files:
        with file.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                if row.get("tag") not in tags:
                    continue
                ts = parse_iso8601(row["t"])
                if start_dt is not None and ts < start_dt:
                    continue
                if end_dt is not None and ts > end_dt:
                    continue
                raw[row["tag"]].append((ts, float(row["v"])))

    series: list[Serie] = []
    for tag in tags:
        points = raw.get(tag, [])
        if agg == "raw":
            points = sorted(points, key=lambda item: item[0])
            done: list[tuple[datetime, float]] = points
        else:
            done = _aggregate_hourly(points, agg)
        series.append(Serie(tag=tag, points=tuple(Point(t=dt.isoformat(), v=v) for dt, v in done)))
    return series


def _aggregate_hourly(
    points: list[tuple[datetime, float]], agg: str
) -> list[tuple[datetime, float]]:
    """Group samples by UTC hour and reduce each bucket with ``agg``."""
    buckets: dict[datetime, list[float]] = defaultdict(list)
    for ts, value in points:
        buckets[ts.replace(minute=0, second=0, microsecond=0)].append(value)

    out: list[tuple[datetime, float]] = []
    for bucket_ts in sorted(buckets):
        values = buckets[bucket_ts]
        if agg == "avg":
            reduced = sum(values) / len(values)
        elif agg == "min":
            reduced = min(values)
        else:  # max
            reduced = max(values)
        out.append((bucket_ts, float(reduced)))
    return out
