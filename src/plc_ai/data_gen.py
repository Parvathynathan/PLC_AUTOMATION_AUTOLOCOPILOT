"""Historical data generator (Phase 2, Layer 1 support).

Produces a realistic multi-day history for every simulated tag as a single
CSV file with columns ``tag,t,v`` — the exact layout :func:`plc_ai.history.load_series`
reads back for the ``historial_sensores`` MCP tool:

- ``t``      ISO-8601 UTC timestamp of the sample.
- ``v``      deterministic value from :func:`plc_ai.opcua_simulator.compute_tag_value`
             at the corresponding simulation time (fixed seed → reproducible).

Sampling: 1 sample every ``--interval-min`` minutes (default 10), for
``--days`` days. Simulation seconds advance sample-to-sample, so slow drift
(operating hours accumulate ``+1 h`` per simulated minute) and the injected
fault windows of the machine specs appear in the data exactly as a historian
would record them.

Files produced are runtime data, not source: ``data/historical/`` is
gitignored. A one-day slice is committed as ``data/fixtures/history_1d_example.csv``
(see the ``--start`` option) so tests exercise the reader deterministically.

CLI::

    PYTHONPATH=src python3 -m plc_ai.data_gen --days 7 --out data/historical
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from plc_ai.opcua_simulator import DEFAULT_SEED, DEFAULT_SPECS, MachineSpec, compute_tag_value

__all__ = ["DEFAULT_HIST_FILE", "generate_history_csv", "main"]


DEFAULT_HIST_FILE = "history.csv"
"""Name of the CSV written by :func:`generate_history_csv`."""


def generate_history_csv(
    out_path: Path,
    *,
    specs: tuple[MachineSpec, ...] = DEFAULT_SPECS,
    days: int = 7,
    interval_min: int = 10,
    seed: int = DEFAULT_SEED,
    start: datetime | None = None,
) -> Path:
    """Generate ``days`` of per-``interval_min`` samples for every tag in one CSV.

    Args:
        out_path: destination CSV file (parent dirs are created as needed).
        specs: machine park to synthesise (default: the bundled simulator park).
        days: how many 24 h windows to cover.
        interval_min: sampling period in minutes (default 10 → 1 sample/10 min).
        seed: determinism seed passed straight to ``compute_tag_value``.
        start: anchor timestamp of the *oldest* sample. Default: the current
            UTC time truncated to the interval boundary.

    Returns:
        The path of the written file.

    Notes:
        ``start`` of ``2026-09-04T00:00:00Z`` reproduces the committed
        ``data/fixtures/history_1d_example.csv`` byte-for-byte (same seed).
    """
    interval = timedelta(minutes=interval_min)
    samples_per_day = 24 * 60 // interval_min
    n_points = samples_per_day * days

    if start is None:
        now = datetime.now(UTC).replace(microsecond=0)
        start = now - timedelta(days=days - 1)
        # Align the anchor to an interval boundary so bucket math is exact.
        anchor_minutes = start.minute - (start.minute % interval_min)
        start = start.replace(minute=anchor_minutes, second=0)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = _build_rows(specs, n_points, interval, start, seed)
    with out_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["tag", "t", "v"])
        writer.writerows(rows)
    return out_path


def _build_rows(
    specs: tuple[MachineSpec, ...],
    n_points: int,
    interval: timedelta,
    start: datetime,
    seed: int,
) -> list[tuple[str, str, float | int]]:
    rows: list[tuple[str, str, float | int]] = []
    for machine in specs:
        for tag in machine.tags:
            # Oldest sample first → simulation time starts at 0 and grows,
            # matching the writer of the live simulator.
            for k in range(n_points):
                sim_t = float(k) * interval.total_seconds()
                ts = start + k * interval
                value = compute_tag_value(machine, tag, sim_t, seed)
                rows.append((f"{machine.name}.{tag.name}", ts.isoformat(), value))
    return rows


def _arg_iso(value: str) -> datetime:
    """Parse an ISO-8601 CLI timestamp (``Z`` tolerated)."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point (``python3 -m plc_ai.data_gen``)."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=7, help="days of history (default 7)")
    parser.add_argument("--interval-min", type=int, default=10, help="sampling period (default 10)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="determinism seed")
    parser.add_argument(
        "--start",
        type=_arg_iso,
        default=None,
        help="ISO-8601 timestamp of the oldest sample (default: now-aligned)",
    )
    parser.add_argument("--out", type=Path, default=Path("data/historical") / DEFAULT_HIST_FILE)
    args = parser.parse_args(argv)

    if args.days < 1 or args.interval_min < 1:
        parser.error("--days and --interval-min must be >= 1")

    path = generate_history_csv(
        args.out,
        days=args.days,
        interval_min=args.interval_min,
        seed=args.seed,
        start=args.start,
    )
    n_rows = sum(1 for _ in path.open(encoding="utf-8")) - 1
    print(f"wrote {n_rows} rows -> {path}", file=sys.stdout)
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised via CLI in docs
    sys.exit(main())
