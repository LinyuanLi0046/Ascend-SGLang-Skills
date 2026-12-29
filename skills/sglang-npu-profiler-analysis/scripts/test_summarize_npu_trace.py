"""Regression checks for the NPU trace summarizer review comments."""

import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("summarize_npu_trace.py")
sys.path.insert(0, str(SCRIPT.parent))
import summarize_npu_trace as summarizer  # noqa: E402


class PickTimeTest(unittest.TestCase):
    def test_zero_device_duration_falls_through_to_host(self):
        row = {
            "Device Total Duration(us)": "0",
            "Host Total Duration(us)": "2000",
        }
        self.assertAlmostEqual(summarizer._pick_time(row), 2.0)

    def test_start_time_and_na_are_not_durations(self):
        row = {
            "Device Total Duration(us)": "N/A",
            "Start Time": "12345",
            "Host Total Duration(us)": "-",
        }
        self.assertEqual(summarizer._pick_time(row), 0.0)

    def test_positive_device_duration_wins(self):
        row = {
            "Device Total Duration(us)": "1500",
            "Host Total Duration(us)": "9000",
        }
        self.assertAlmostEqual(summarizer._pick_time(row), 1.5)


class AggregateTest(unittest.TestCase):
    def test_same_name_rows_sum_and_share_uses_all_rows(self):
        rows = [
            {"Op Name": "matmul", "Device Total Duration(us)": "1000"},
            {"Op Name": "matmul", "Device Total Duration(us)": "1000"},
            {"Op Name": "allgather", "Device Total Duration(us)": "1000"},
        ]
        ranked = summarizer._aggregate(rows)
        self.assertEqual(ranked[0], ("matmul", 2.0))
        top = ranked[:1]
        total = sum(millis for _, millis in ranked)
        table = summarizer._render_table("Top Operators", top, total)
        self.assertIn("| 66.7 |", table)
        self.assertNotIn("| 100.0 |", table)


class CliTest(unittest.TestCase):
    def test_missing_trace_dir_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "nope"
            out = Path(tmp) / "report.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--trace-dir",
                    str(missing),
                    "--markdown-out",
                    str(out),
                ],
                capture_output=True,
                text=True,
            )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("trace dir not found", proc.stderr)
        self.assertFalse(out.exists())

    def test_json_sidecar_uses_aggregated_share(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "ASCEND_PROFILER_OUTPUT"
            trace.mkdir()
            with (trace / "operator_details.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=[
                        "Op Name",
                        "Device Total Duration(us)",
                        "Host Total Duration(us)",
                        "Start Time",
                    ],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "Op Name": "matmul",
                        "Device Total Duration(us)": "1000",
                        "Host Total Duration(us)": "0",
                        "Start Time": "1",
                    }
                )
                writer.writerow(
                    {
                        "Op Name": "matmul",
                        "Device Total Duration(us)": "1000",
                        "Host Total Duration(us)": "0",
                        "Start Time": "2",
                    }
                )
                writer.writerow(
                    {
                        "Op Name": "allgather",
                        "Device Total Duration(us)": "0",
                        "Host Total Duration(us)": "1000",
                        "Start Time": "99999",
                    }
                )
            out = Path(tmp) / "npu_profile_report.md"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--trace-dir",
                    str(trace),
                    "--top",
                    "1",
                    "--markdown-out",
                    str(out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            payload = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual(payload["operators"][0]["name"], "matmul")
        self.assertAlmostEqual(payload["operators"][0]["time_ms"], 2.0)
        self.assertAlmostEqual(payload["operators"][0]["share_pct"], 66.6667)
        self.assertAlmostEqual(payload["operator_total_ms"], 3.0)


if __name__ == "__main__":
    unittest.main()
