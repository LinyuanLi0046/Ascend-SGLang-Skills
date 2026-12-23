#!/usr/bin/env python3
"""Summarize Ascend NPU profiler CSV exports into a markdown and JSON report."""

import argparse
import csv
import json
import sys
from pathlib import Path

_PREFERRED_TIME_KEYS = (
    "Device Total Duration(us)",
    "Device Self Duration(us)",
    "Host Total Duration(us)",
    "Host Self Duration(us)",
    "Device Total Duration With AICore(us)",
    "Device Self Duration With AICore(us)",
    "Total Time (us)",
    "Total Time (ms)",
    "Duration (us)",
    "Duration (ms)",
    "Duration(us)",
    "Device Duration (us)",
    "Device Duration (ms)",
    "aicore_time(us)",
)

_NON_NUMERIC = {"", "n/a", "na", "none", "nan", "-"}


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        sample = f.read(4096)
    if not sample.strip():
        return []
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.DictReader(f, delimiter=delimiter))


def _pick_name(row: dict[str, str]) -> str:
    for key in ("Op Name", "Operator Name", "Name", "Kernel Name", "op_name"):
        if key in row and row[key]:
            return row[key]
    return next(iter(row.values()), "unknown")


def _parse_number(raw: str | None) -> float | None:
    text = str(raw if raw is not None else "").replace(",", "").strip()
    if text.lower() in _NON_NUMERIC:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _to_ms(key: str, value: float) -> float:
    lowered = key.lower()
    if "(ms)" in lowered or lowered.endswith("_ms") or " ms" in lowered:
        return value
    return value / 1000.0


def _iter_time_keys(row: dict[str, str]):
    seen = set()
    for key in _PREFERRED_TIME_KEYS:
        if key in row:
            seen.add(key)
            yield key
    for key in row:
        if key in seen:
            continue
        lowered = key.lower()
        if "start" in lowered or "end" in lowered:
            continue
        if "duration" not in lowered and "total time" not in lowered:
            continue
        yield key


def _pick_time(row: dict[str, str]) -> float:
    """Return duration in milliseconds.

    A numeric zero does not stop the search. CPU-side ops often record
    ``Device Total Duration(us)`` as ``"0"`` and put the real cost in a host
    duration column. ``Start Time`` is not a duration.
    """
    for key in _iter_time_keys(row):
        value = _parse_number(row.get(key))
        if value is None:
            continue
        millis = _to_ms(key, value)
        if millis > 0:
            return millis
    return 0.0


def _aggregate(rows: list[dict[str, str]]) -> list[tuple[str, float]]:
    """Sum per-invocation rows by operator or kernel name."""
    totals: dict[str, float] = {}
    for row in rows:
        millis = _pick_time(row)
        if millis <= 0:
            continue
        name = _pick_name(row)
        totals[name] = totals.get(name, 0.0) + millis
    return sorted(totals.items(), key=lambda item: item[1], reverse=True)


def _render_table(
    title: str, ranked: list[tuple[str, float]], total_ms: float
) -> str:
    if not ranked:
        return f"## {title}\n\n_No data found._\n"
    denominator = total_ms if total_ms > 0 else 1.0
    lines = [
        f"## {title}",
        "",
        "| Rank | Name | Time (ms) | Share (%) |",
        "| ---: | --- | ---: | ---: |",
    ]
    for index, (name, millis) in enumerate(ranked, start=1):
        share = 100.0 * millis / denominator
        lines.append(f"| {index} | {name} | {millis:.3f} | {share:.1f} |")
    lines.append("")
    return "\n".join(lines)


def _table_records(
    ranked: list[tuple[str, float]], total_ms: float
) -> list[dict[str, float | int | str]]:
    denominator = total_ms if total_ms > 0 else 1.0
    return [
        {
            "rank": index,
            "name": name,
            "time_ms": round(millis, 6),
            "share_pct": round(100.0 * millis / denominator, 4),
        }
        for index, (name, millis) in enumerate(ranked, start=1)
    ]


def summarize(trace_dir: Path, top: int) -> dict:
    op_all = _aggregate(_read_csv(trace_dir / "operator_details.csv"))
    kernel_all = _aggregate(_read_csv(trace_dir / "kernel_details.csv"))
    op_total = sum(millis for _, millis in op_all)
    kernel_total = sum(millis for _, millis in kernel_all)
    op_top = op_all[:top]
    kernel_top = kernel_all[: min(top, 10)]
    return {
        "trace_dir": str(trace_dir),
        "operators": _table_records(op_top, op_total),
        "operator_total_ms": round(op_total, 6),
        "kernels": _table_records(kernel_top, kernel_total),
        "kernel_total_ms": round(kernel_total, 6),
        "markdown_parts": [
            "# SGLang NPU Trace Summary",
            "",
            f"Trace directory: `{trace_dir}`",
            "",
            _render_table("Top Operators", op_top, op_total),
            _render_table("Top Kernels", kernel_top, kernel_total),
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trace-dir", required=True, help="ASCEND_PROFILER_OUTPUT directory"
    )
    parser.add_argument("--top", type=int, default=20)
    parser.add_argument("--markdown-out", required=True)
    args = parser.parse_args()

    trace_dir = Path(args.trace_dir)
    if not trace_dir.is_dir():
        print(f"trace dir not found: {trace_dir}", file=sys.stderr)
        return 1

    report = summarize(trace_dir, args.top)
    markdown_out = Path(args.markdown_out)
    markdown_out.parent.mkdir(parents=True, exist_ok=True)
    markdown_out.write_text("\n".join(report["markdown_parts"]), encoding="utf-8")
    json_out = markdown_out.with_suffix(".json")
    payload = {
        key: value
        for key, value in report.items()
        if key != "markdown_parts"
    }
    json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {markdown_out}")
    print(f"Wrote {json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
