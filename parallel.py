"""
parallel.py - the parallel version with multiprocessing  (Partner B)

    python parallel.py data/access_1M.log --workers 4
    python parallel.py data/access_1M.log --workers 8 --chunk-mb 1 --mode imap_unordered
    python parallel.py data/access_1M.log --workers 4 --split lines     (the rejected design)

DESIGN (see DESIGN.md / GUIDE.md):
  1. The parent does NOT read the file.  It only looks at the file size and
     cuts [0, size) into byte ranges ("chunks"):  (0, c), (c, 2c), ...
  2. Each task sent to a worker is tiny: (path, start, end).
  3. The worker opens the file itself, seeks to its range, lines it up on
     whole lines (rule below), parses them into a SMALL summary (counts per
     page / client / hour) and returns only that summary - never raw lines.
  4. The parent merges the summaries (+, min, max on integers) and builds the
     same report as serial.py, using the same code from common.py.

THE BOUNDARY RULE - "a line belongs to the chunk in which it STARTS":
  * a worker whose chunk starts at `start` > 0 first skips forward to the
    first line that begins at or after `start` (that partial line belongs to
    the previous chunk);
  * it then takes every line that begins before `end`, and finishes the last
    one even if it runs past `end`.
  So every line is processed exactly once: none lost, none counted twice,
  none cut in half - for ANY chunk size, even 1 byte (verify.py tests that).

Style follows Lab 6: Pool with `with`, map / imap_unordered / map_async,
the  if __name__ == "__main__":  guard (required on Windows, which starts
workers with "spawn"), cpu_count(), time.perf_counter().
"""

import argparse
import math
import os
import pickle
import time
from multiprocessing import Pool, cpu_count

from common import (add_lines, build_report, format_report, merge_summaries,
                    new_summary, save_report, split_lines)

CHUNKS_PER_WORKER = 4      # default: 4 chunks per worker (load balance vs. overhead)
MODES = ("map", "imap_unordered", "map_async")

# Only for `python verify.py --self-test`: switches the boundary rule OFF so we can
# show that verify.py really catches a broken split.  Read from an environment
# variable because worker processes inherit the environment.  Never set normally.
NAIVE_SPLIT = os.environ.get("LOGA_NAIVE_SPLIT") == "1"


# ----------------------------------------------------------------------------
# Planning the chunks (parent)
# ----------------------------------------------------------------------------
def default_chunk_bytes(file_size, workers):
    return max(1, math.ceil(file_size / (workers * CHUNKS_PER_WORKER)))


def make_chunks(file_size, chunk_bytes):
    """Cut [0, file_size) into consecutive byte ranges of chunk_bytes (last one shorter)."""
    chunks, start = [], 0
    while start < file_size:
        end = min(start + chunk_bytes, file_size)
        chunks.append((start, end))
        start = end
    return chunks


# ----------------------------------------------------------------------------
# Reading one chunk (worker) - the boundary rule lives here
# ----------------------------------------------------------------------------
def read_chunk(f, start, end):
    """Return the bytes of every line that STARTS inside [start, end)."""
    if NAIVE_SPLIT:               # the WRONG way: cut lines in half at the boundaries
        f.seek(start)
        return f.read(end - start)
    if start > 0:
        f.seek(start - 1)
        f.readline()              # skip the rest of the line that began before `start`
    else:                         # (if byte start-1 is "\n", this reads just that "\n")
        f.seek(0)
    pos = f.tell()
    if pos >= end:
        return b""                # no line starts in this chunk (e.g. inside one long line)
    data = f.read(end - pos)
    if data and not data.endswith(b"\n"):
        data += f.readline()      # finish the last line, which crosses `end`
    return data


def _summarize_range(path, start, end):
    """Read + parse one chunk.  Returns (summary, read_seconds, parse_seconds)."""
    t0 = time.perf_counter()
    with open(path, "rb") as f:
        lines = split_lines(read_chunk(f, start, end))
    t1 = time.perf_counter()
    summary = add_lines(new_summary(), lines)
    t2 = time.perf_counter()
    return summary, t1 - t0, t2 - t1


def summarize_chunk(task):
    """WORKER FUNCTION (runs in a child process).  task = (path, start, end).

    We pickle the summary ourselves so the cost of "passing data between
    processes" can be measured: the worker times pickle.dumps, the parent
    times pickle.loads.
    """
    path, start, end = task
    summary, t_read, t_parse = _summarize_range(path, start, end)
    t0 = time.perf_counter()
    blob = pickle.dumps(summary, protocol=pickle.HIGHEST_PROTOCOL)
    t_ser = time.perf_counter() - t0
    return blob, (t_read, t_parse, t_ser, os.getpid(), len(blob))


def summarize_line_list(lines):
    """WORKER FUNCTION for the REJECTED design: the parent sends the raw lines."""
    t0 = time.perf_counter()
    summary = add_lines(new_summary(), lines)
    t1 = time.perf_counter()
    blob = pickle.dumps(summary, protocol=pickle.HIGHEST_PROTOCOL)
    t_ser = time.perf_counter() - t1
    return blob, (0.0, t1 - t0, t_ser, os.getpid(), len(blob))


# ----------------------------------------------------------------------------
# The parallel run (parent)
# ----------------------------------------------------------------------------
def run_parallel(path, workers, chunk_bytes=None, mode="map", split="bytes", pool=None):
    """Return (report, timings).

    workers     number of worker processes
    chunk_bytes size of one chunk; None = file_size / (workers * 4)
    mode        "map", "imap_unordered" or "map_async"
    split       "bytes" (our design) or "lines" (rejected: parent ships raw lines)
    pool        an existing Pool to reuse (verify.py uses this); None = create one
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    t_start = time.perf_counter()
    size = os.path.getsize(path)
    if chunk_bytes is None:
        chunk_bytes = default_chunk_bytes(size, workers)

    own_pool = pool is None
    if own_pool:
        pool = Pool(processes=workers)
    t_pool = time.perf_counter()

    # --- plan the tasks -----------------------------------------------------
    if split == "bytes":
        tasks = [(path, s, e) for s, e in make_chunks(size, chunk_bytes)]
        func = summarize_chunk
    elif split == "lines":
        with open(path, "rb") as f:
            lines = split_lines(f.read())
        n_tasks = max(1, math.ceil(size / chunk_bytes))
        per_task = max(1, math.ceil(len(lines) / n_tasks))
        tasks = [lines[i:i + per_task] for i in range(0, len(lines), per_task)]
        func = summarize_line_list
    else:
        raise ValueError("split must be 'bytes' or 'lines'")
    t_plan = time.perf_counter()

    # --- run the workers and merge --------------------------------------------
    total = new_summary()
    deser = merge = 0.0
    stats = []

    def absorb(result):
        nonlocal deser, merge
        blob, st = result
        a = time.perf_counter()
        part = pickle.loads(blob)
        b = time.perf_counter()
        merge_summaries(total, part)
        c = time.perf_counter()
        deser += b - a
        merge += c - b
        stats.append(st)

    try:
        if mode == "map":                       # blocks until ALL results are back, in order
            for result in pool.map(func, tasks, chunksize=1):
                absorb(result)
        elif mode == "imap_unordered":          # merge each result as soon as it arrives
            for result in pool.imap_unordered(func, tasks, chunksize=1):
                absorb(result)
        else:                                   # map_async: returns at once; .get() waits
            async_result = pool.map_async(func, tasks, chunksize=1)
            for result in async_result.get():
                absorb(result)
        t_work = time.perf_counter()
    finally:
        if own_pool:
            pool.close()
            pool.join()
    t_closed = time.perf_counter()

    report = build_report(total)
    t_end = time.perf_counter()

    # --- time breakdown -------------------------------------------------------
    busy = {}
    for t_read, t_parse, t_ser, pid, _ in stats:
        busy[pid] = busy.get(pid, 0.0) + t_read + t_parse + t_ser
    mean_busy = sum(busy.values()) / workers if busy else 0.0
    timings = {
        "total": t_end - t_start,
        "pool_start": t_pool - t_start,
        "plan": t_plan - t_pool,                                   # incl. parent read for split=lines
        "work_phase": t_work - t_plan,                             # wall time while workers run
        "worker_read": sum(s[0] for s in stats) / workers,         # average per worker
        "worker_parse": sum(s[1] for s in stats) / workers,
        "worker_serialize": sum(s[2] for s in stats) / workers,
        "deserialize": deser,
        "merge": merge,
        "pool_stop": t_closed - t_work,
        "report": t_end - t_closed,
        "tasks": len(tasks),
        "chunk_bytes": chunk_bytes,
        "result_bytes": sum(s[4] for s in stats),
        "processes_used": len(busy),
        "imbalance": (max(busy.values()) / mean_busy) if mean_busy else 1.0,
    }
    accounted = (timings["pool_start"] + timings["plan"] + timings["worker_read"] + timings["worker_parse"]
                 + timings["worker_serialize"] + deser + merge + timings["pool_stop"] + timings["report"])
    timings["other"] = max(0.0, timings["total"] - accounted)      # waiting, IPC, idle, imbalance
    return report, timings


def print_timings(t):
    print(f"  pool start {t['pool_start']:.3f}s | plan {t['plan']:.3f}s | per-worker: read {t['worker_read']:.3f}s "
          f"parse {t['worker_parse']:.3f}s serialize {t['worker_serialize']:.3f}s | "
          f"deserialize {t['deserialize']:.3f}s merge {t['merge']:.3f}s | pool stop {t['pool_stop']:.3f}s | "
          f"report {t['report']:.3f}s | other/idle {t['other']:.3f}s")
    print(f"  {t['tasks']} tasks of {t['chunk_bytes'] / 1e6:.2f} MB, {t['processes_used']} processes did work, "
          f"results {t['result_bytes'] / 1e6:.2f} MB, imbalance {t['imbalance']:.2f}")


def main():
    ap = argparse.ArgumentParser(description="Parallel access-log analyser (multiprocessing).")
    ap.add_argument("log")
    ap.add_argument("--workers", type=int, default=cpu_count())
    ap.add_argument("--chunk-mb", type=float, default=None, help="chunk size in MB (default: size/(workers*4))")
    ap.add_argument("--mode", choices=MODES, default="map")
    ap.add_argument("--split", choices=("bytes", "lines"), default="bytes")
    ap.add_argument("--out", default="reports/report_parallel.json")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    chunk = None if args.chunk_mb is None else max(1, int(args.chunk_mb * 1_000_000))
    report, t = run_parallel(args.log, args.workers, chunk, args.mode, args.split)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    save_report(report, args.out)
    if not args.quiet:
        print(format_report(report))
    print(f"parallel ({args.workers} workers, {args.mode}, split={args.split}): TOTAL {t['total']:.3f}s -> {args.out}")
    print_timings(t)


if __name__ == "__main__":
    main()
