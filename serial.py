"""
serial.py - the serial baseline  (Partner A)

    python serial.py data/access_1M.log --out reports/report_serial.json

One process, one pass:  read the file -> cut into lines -> parse every line
into one summary -> build the report.  This is the program the parallel
version must beat, and the answer the parallel version must match exactly.
"""

import argparse
import os
import time

from common import add_lines, build_report, format_report, new_summary, save_report, split_lines


def run_serial(path):
    """Return (report, timings).  timings: read, parse, report, total (seconds)."""
    t0 = time.perf_counter()
    with open(path, "rb") as f:          # binary: byte-exact, no newline translation
        data = f.read()
    lines = split_lines(data)
    t1 = time.perf_counter()

    summary = new_summary()
    add_lines(summary, lines)
    t2 = time.perf_counter()

    report = build_report(summary)
    t3 = time.perf_counter()
    return report, {"read": t1 - t0, "parse": t2 - t1, "report": t3 - t2, "total": t3 - t0}


def main():
    ap = argparse.ArgumentParser(description="Serial access-log analyser (baseline).")
    ap.add_argument("log")
    ap.add_argument("--out", default="reports/report_serial.json")
    ap.add_argument("--quiet", action="store_true", help="do not print the report")
    args = ap.parse_args()

    report, t = run_serial(args.log)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    save_report(report, args.out)
    if not args.quiet:
        print(format_report(report))
    print(f"serial: read {t['read']:.3f}s  parse {t['parse']:.3f}s  report {t['report']:.3f}s  "
          f"TOTAL {t['total']:.3f}s  -> {args.out}")


if __name__ == "__main__":
    main()
