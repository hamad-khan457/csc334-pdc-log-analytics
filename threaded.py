"""
threaded.py - the SAME job with threads instead of processes  (Partner B)

    python threaded.py data/access_1M.log --workers 4

Exactly the same chunks and the same per-chunk function as parallel.py, but
run by a ThreadPoolExecutor (Lab 5 style).  Threads share one Python
interpreter, and the GIL lets only one thread run Python bytecode at a time.
Parsing is pure-Python CPU work, so threads cannot run it in parallel: expect
a speed-up of about 1x (or slightly worse).  File reading releases the GIL,
but reading is only a small part of the time, so it hardly helps.
This file exists to MEASURE that, for the threads-vs-processes comparison.
"""

import argparse
import os
import time
from concurrent.futures import ThreadPoolExecutor
from multiprocessing import cpu_count

from common import build_report, format_report, merge_summaries, new_summary, save_report
from parallel import _summarize_range, default_chunk_bytes, make_chunks


def run_threaded(path, workers, chunk_bytes=None):
    """Return (report, timings).  No pickling needed: threads share memory."""
    t0 = time.perf_counter()
    size = os.path.getsize(path)
    if chunk_bytes is None:
        chunk_bytes = default_chunk_bytes(size, workers)
    tasks = make_chunks(size, chunk_bytes)

    total = new_summary()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for summary, _t_read, _t_parse in ex.map(lambda se: _summarize_range(path, se[0], se[1]), tasks):
            merge_summaries(total, summary)
    t1 = time.perf_counter()
    report = build_report(total)
    t2 = time.perf_counter()
    return report, {"total": t2 - t0, "work": t1 - t0, "report": t2 - t1, "tasks": len(tasks)}


def main():
    ap = argparse.ArgumentParser(description="Threaded access-log analyser (for the GIL comparison).")
    ap.add_argument("log")
    ap.add_argument("--workers", type=int, default=cpu_count())
    ap.add_argument("--chunk-mb", type=float, default=None)
    ap.add_argument("--out", default="reports/report_threaded.json")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    chunk = None if args.chunk_mb is None else max(1, int(args.chunk_mb * 1_000_000))
    report, t = run_threaded(args.log, args.workers, chunk)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    save_report(report, args.out)
    if not args.quiet:
        print(format_report(report))
    print(f"threaded ({args.workers} threads, {t['tasks']} tasks): TOTAL {t['total']:.3f}s -> {args.out}")


if __name__ == "__main__":
    main()
