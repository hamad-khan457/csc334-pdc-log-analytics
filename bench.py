"""
bench.py - every benchmark of the project, measured honestly  (Partner B, analysed together)

    python bench.py                      (all experiments, 5 rounds each, ~25 min)
    python bench.py --only workers,split --repeats 5

Rules from the handout that this script follows:
  * every measurement is repeated REPEATS (default 5) times and the MEDIAN is
    reported (min and max are kept too, to show the spread);
  * the same machine for all runs; its hardware is saved in results/hardware.json;
  * S = T_serial / T_parallel  and  E = S / p;
  * the same I/O is inside the timing of both versions: both start from the
    file name on disk and end with the finished report.  The parallel time
    ALSO includes starting and stopping its worker processes, because a real
    user would pay for that too;
  * before measuring, every log is read once so it is in the OS file cache
    (all runs see a "warm" disk - stated in the results).

INTERLEAVED ROUNDS (why the numbers can be trusted on a laptop):
    A laptop CPU changes its clock speed all the time (turbo, heat, charger).
    If we measured "serial 5 times, then p=2 five times, then p=4 ..." a clock
    change in the middle would make one configuration look faster than it is.
    So each experiment runs in ROUNDS:
        round 1: serial, config A, config B, config C, ...
        round 2: serial, config A, config B, config C, ...   (x5)
    Every configuration - including its own serial baseline - sees the same
    mix of fast and slow moments, and the medians stay comparable.

Experiments (each writes results/<name>.csv):
  workers  speed-up / efficiency / Karp-Flatt serial fraction for p = 1..16,
           plus the time breakdown (read, parse, transfer, merge, ...) -> breakdown.csv
  chunks   chunk size x number of workers (plus load imbalance)
  modes    Pool.map vs imap_unordered vs map_async
  threads  threads (ThreadPoolExecutor) vs processes (Pool) on the same job
  split    our design (byte ranges) vs the rejected one (parent sends raw lines)
  sizes    speed-up against problem size (250K, 500K, 1M, 2M lines)
  disk     raw read speed of the disk vs parse speed of the CPU
"""

import argparse
import csv
import json
import os
import platform
import statistics
import subprocess
import sys
import time

from gen_log import generate
from parallel import run_parallel
from serial import run_serial
from threaded import run_threaded

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RESULTS = os.path.join(HERE, "results")
MAIN_LOG = os.path.join(DATA, "access_1M.log")
SIZES = [("250K", 250_000), ("500K", 500_000), ("1M", 1_000_000), ("2M", 2_000_000)]
EXPERIMENTS = ["workers", "chunks", "modes", "threads", "split", "sizes", "disk"]


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def log(msg):
    print(msg, flush=True)
    with open(os.path.join(RESULTS, "bench_log.txt"), "a", encoding="utf-8") as f:
        f.write(msg + "\n")


def hardware_info():
    info = {"python": sys.version.split()[0], "os": platform.platform(), "logical_cpus": os.cpu_count()}
    try:
        if sys.platform == "win32":
            cmd = ("$c=Get-CimInstance Win32_Processor; $m=Get-CimInstance Win32_ComputerSystem; "
                   "@{cpu=$c.Name; cores=$c.NumberOfCores; ram_gb=[math]::Round($m.TotalPhysicalMemory/1GB,1)}"
                   " | ConvertTo-Json")
            out = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                                 capture_output=True, text=True, timeout=30).stdout
            info.update(json.loads(out))
        else:
            with open("/proc/cpuinfo") as f:
                info["cpu"] = next(l.split(":", 1)[1].strip() for l in f if l.startswith("model name"))
            with open("/proc/meminfo") as f:
                info["ram_gb"] = round(int(f.readline().split()[1]) / 1024 ** 2, 1)
    except Exception as e:                     # hardware info is nice-to-have, never fatal
        info["note"] = f"could not read CPU details: {e}"
    return info


def log_path(label):
    return MAIN_LOG if label == "1M" else os.path.join(DATA, f"access_{label}.log")


def ensure_logs(labels):
    for label, n in SIZES:
        if label in labels and not os.path.exists(log_path(label)):
            log(f"generating {label} log ...")
            generate(n, 42, log_path(label))


def warm_cache(path):
    with open(path, "rb") as f:
        while f.read(16 << 20):
            pass


def serial_fn(path):
    return lambda: run_serial(path)[1]


def parallel_fn(path, p, chunk=None, mode="map", split="bytes"):
    return lambda: run_parallel(path, p, chunk, mode, split)[1]


def threaded_fn(path, p):
    return lambda: run_threaded(path, p)[1]


def rounds(configs, repeats):
    """Run every config once per round, `repeats` rounds (interleaved).

    configs: list of (key, fn) where fn() returns a timings dict with "total".
    Returns {key: {"median", "min", "max", "extras"}}.
    """
    times = {k: [] for k, _ in configs}
    extras = {k: [] for k, _ in configs}
    for _ in range(repeats):
        for key, fn in configs:
            t = fn()
            times[key].append(t["total"])
            extras[key].append(t)
    return {k: {"median": statistics.median(times[k]), "min": min(times[k]), "max": max(times[k]),
                "extras": extras[k]} for k in times}


def med(extras, key):
    return statistics.median(e[key] for e in extras)


def write_csv(name, rows):
    if not rows:
        return
    with open(os.path.join(RESULTS, name + ".csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    log(f"  -> results/{name}.csv")


def karp_flatt(speedup, p):
    """Experimentally determined serial fraction e = (1/S - 1/p) / (1 - 1/p)."""
    return (1 / speedup - 1 / p) / (1 - 1 / p) if p > 1 else float("nan")


def r4(x):
    return round(x, 4)


def log_serial(res):
    s = res["serial"]
    log(f"  serial          median {s['median']:.3f}s (min {s['min']:.3f}, max {s['max']:.3f})")


# ----------------------------------------------------------------------------
# experiments
# ----------------------------------------------------------------------------
def exp_workers(R):
    log("\n[workers] speed-up and efficiency vs number of worker processes (1M lines)")
    ps = (1, 2, 3, 4, 5, 6, 8, 12, 16)
    res = rounds([("serial", serial_fn(MAIN_LOG))] + [(p, parallel_fn(MAIN_LOG, p)) for p in ps], R)
    log_serial(res)
    ts = res["serial"]["median"]
    sx = res["serial"]["extras"]
    rows = [{"p": 0, "label": "serial", "median_s": r4(ts), "min_s": r4(res["serial"]["min"]),
             "max_s": r4(res["serial"]["max"]), "speedup": 1.0, "efficiency": 1.0, "karp_flatt": ""}]
    breakdown = [{"config": "serial", "setup": 0.0, "read": r4(med(sx, "read")), "parse": r4(med(sx, "parse")),
                  "transfer": 0.0, "merge": 0.0, "report": r4(med(sx, "report")), "other": 0.0, "total": r4(ts)}]
    for p in ps:
        m, ex = res[p]["median"], res[p]["extras"]
        s = ts / m
        rows.append({"p": p, "label": f"{p} workers", "median_s": r4(m), "min_s": r4(res[p]["min"]),
                     "max_s": r4(res[p]["max"]), "speedup": round(s, 3), "efficiency": round(s / p, 3),
                     "karp_flatt": round(karp_flatt(s, p), 4) if p > 1 else ""})
        setup = med(ex, "pool_start") + med(ex, "pool_stop") + med(ex, "plan")
        breakdown.append({"config": f"p={p}", "setup": r4(setup), "read": r4(med(ex, "worker_read")),
                          "parse": r4(med(ex, "worker_parse")),
                          "transfer": r4(med(ex, "worker_serialize") + med(ex, "deserialize")),
                          "merge": r4(med(ex, "merge")), "report": r4(med(ex, "report")),
                          "other": r4(med(ex, "other")), "total": r4(m)})
        log(f"  p={p:<2} median {m:.3f}s  S={s:.2f}  E={s / p:.2f}  KF={karp_flatt(s, p) if p > 1 else 0:.3f}  "
            f"(parse/worker {med(ex, 'worker_parse'):.2f}s, setup {setup:.2f}s, "
            f"transfer {breakdown[-1]['transfer']:.2f}s, merge {med(ex, 'merge'):.2f}s, other {med(ex, 'other'):.2f}s)")
    write_csv("workers", rows)
    write_csv("breakdown", breakdown)


def exp_chunks(R):
    log("\n[chunks] chunk size x number of workers (1M lines, Pool.map)")
    sizes = (("0.1 MB", 100_000), ("0.5 MB", 500_000), ("2 MB", 2_000_000),
             ("8 MB", 8_000_000), ("31 MB", 31_000_000), ("auto", None))
    configs = [("serial", serial_fn(MAIN_LOG))]
    for p in (2, 4, 8):
        for label, cb in sizes:
            configs.append(((p, label), parallel_fn(MAIN_LOG, p, cb)))
    res = rounds(configs, R)
    log_serial(res)
    ts = res["serial"]["median"]
    rows = []
    for p in (2, 4, 8):
        for label, _ in sizes:
            r = res[(p, label)]
            ex = r["extras"]
            rows.append({"p": p, "chunk": label, "chunk_bytes": ex[0]["chunk_bytes"], "tasks": ex[0]["tasks"],
                         "median_s": r4(r["median"]), "min_s": r4(r["min"]), "max_s": r4(r["max"]),
                         "speedup": round(ts / r["median"], 3), "imbalance": round(med(ex, "imbalance"), 3),
                         "transfer_s": r4(med(ex, "worker_serialize") + med(ex, "deserialize")),
                         "merge_s": r4(med(ex, "merge"))})
            log(f"  p={p} chunk={label:<7} tasks={ex[0]['tasks']:<4} median {r['median']:.3f}s  "
                f"S={ts / r['median']:.2f}  imbalance {med(ex, 'imbalance'):.2f}  "
                f"transfer+merge {rows[-1]['transfer_s'] + rows[-1]['merge_s']:.2f}s")
    write_csv("chunks", rows)


def exp_modes(R):
    log("\n[modes] Pool.map vs imap_unordered vs map_async (1M lines)")
    modes = ("map", "imap_unordered", "map_async")
    configs = [("serial", serial_fn(MAIN_LOG))]
    configs += [((p, m), parallel_fn(MAIN_LOG, p, None, m)) for p in (4, 8) for m in modes]
    res = rounds(configs, R)
    log_serial(res)
    ts = res["serial"]["median"]
    rows = []
    for p in (4, 8):
        for m in modes:
            r = res[(p, m)]
            rows.append({"p": p, "mode": m, "median_s": r4(r["median"]), "min_s": r4(r["min"]),
                         "max_s": r4(r["max"]), "speedup": round(ts / r["median"], 3)})
            log(f"  p={p} {m:<15} median {r['median']:.3f}s  S={ts / r['median']:.2f}")
    write_csv("modes", rows)


def exp_threads(R):
    log("\n[threads] threads vs processes on the same job (1M lines)")
    ps = (1, 2, 4, 8)
    configs = [("serial", serial_fn(MAIN_LOG))]
    for p in ps:
        configs += [(("threads", p), threaded_fn(MAIN_LOG, p)), (("processes", p), parallel_fn(MAIN_LOG, p))]
    res = rounds(configs, R)
    log_serial(res)
    ts = res["serial"]["median"]
    rows = []
    for p in ps:
        for kind in ("threads", "processes"):
            r = res[(kind, p)]
            rows.append({"p": p, "kind": kind, "median_s": r4(r["median"]), "min_s": r4(r["min"]),
                         "max_s": r4(r["max"]), "speedup": round(ts / r["median"], 3)})
        log(f"  p={p}  threads {res[('threads', p)]['median']:.3f}s (S={ts / res[('threads', p)]['median']:.2f})   "
            f"processes {res[('processes', p)]['median']:.3f}s (S={ts / res[('processes', p)]['median']:.2f})")
    write_csv("threads", rows)


def exp_split(R):
    log("\n[split] byte ranges (worker reads) vs raw lines (parent reads and sends) (1M lines)")
    configs = [("serial", serial_fn(MAIN_LOG))]
    configs += [((p, s), parallel_fn(MAIN_LOG, p, None, "map", s)) for p in (2, 4, 8) for s in ("bytes", "lines")]
    res = rounds(configs, R)
    log_serial(res)
    ts = res["serial"]["median"]
    rows = []
    for p in (2, 4, 8):
        for s in ("bytes", "lines"):
            r = res[(p, s)]
            ex = r["extras"]
            rows.append({"p": p, "split": s, "median_s": r4(r["median"]), "min_s": r4(r["min"]),
                         "max_s": r4(r["max"]), "speedup": round(ts / r["median"], 3),
                         "parent_plan_s": r4(med(ex, "plan")), "other_s": r4(med(ex, "other"))})
            log(f"  p={p} split={s:<5} median {r['median']:.3f}s  S={ts / r['median']:.2f}  "
                f"parent read+split {med(ex, 'plan'):.2f}s  other {med(ex, 'other'):.2f}s")
    write_csv("split", rows)


def exp_sizes(R):
    log("\n[sizes] speed-up against problem size")
    rows = []
    for label, n in SIZES:
        path = log_path(label)
        res = rounds([("serial", serial_fn(path))] + [(p, parallel_fn(path, p)) for p in (2, 4, 8)], R)
        ts = res["serial"]["median"]
        log(f"  {label:<5} serial median {ts:.3f}s")
        rows.append({"lines": n, "label": label, "p": 0, "median_s": r4(ts), "speedup": 1.0, "efficiency": 1.0})
        for p in (2, 4, 8):
            m = res[p]["median"]
            rows.append({"lines": n, "label": label, "p": p, "median_s": r4(m),
                         "speedup": round(ts / m, 3), "efficiency": round(ts / m / p, 3)})
            log(f"  {label:<5} p={p}  median {m:.3f}s  S={ts / m:.2f}  E={ts / m / p:.2f}")
    write_csv("sizes", rows)


def exp_disk(R):
    log("\n[disk] is the disk the bottleneck?  raw read speed vs parse speed (1M lines, warm cache)")
    size = os.path.getsize(MAIN_LOG)

    def read_only():
        t = time.perf_counter()
        with open(MAIN_LOG, "rb") as f:
            f.read()
        return {"total": time.perf_counter() - t}

    res = rounds([("read", read_only), ("serial", serial_fn(MAIN_LOG))], R)
    read_s = res["read"]["median"]
    parse_s = med(res["serial"]["extras"], "parse")
    rows = [{"stage": "read file (warm cache)", "seconds": r4(read_s), "MB_per_s": round(size / 1e6 / read_s, 1)},
            {"stage": "parse (1 core)", "seconds": r4(parse_s), "MB_per_s": round(size / 1e6 / parse_s, 1)}]
    log(f"  read {read_s:.3f}s = {size / 1e6 / read_s:,.0f} MB/s   parse {parse_s:.3f}s = {size / 1e6 / parse_s:.1f} MB/s"
        f"   -> parsing is {parse_s / read_s:.0f}x slower than reading: the CPU, not the disk, is the bottleneck")
    write_csv("disk", rows)


def main():
    ap = argparse.ArgumentParser(description="Run the benchmark experiments.")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--only", default=",".join(EXPERIMENTS), help="comma list of: " + ",".join(EXPERIMENTS))
    args = ap.parse_args()
    chosen = [e.strip() for e in args.only.split(",") if e.strip()]

    os.makedirs(RESULTS, exist_ok=True)
    hw = hardware_info()
    hw["repeats"] = args.repeats
    hw["method"] = "interleaved rounds, median of repeats, warm file cache, AC power"
    hw["date"] = time.strftime("%Y-%m-%d %H:%M")
    with open(os.path.join(RESULTS, "hardware.json"), "w") as f:
        json.dump(hw, f, indent=2)
    log(f"=== bench.py {hw['date']}  repeats={args.repeats}  (interleaved rounds, median reported) ===")
    log(f"hardware: {hw.get('cpu')}  cores={hw.get('cores')}  logical={hw['logical_cpus']}  "
        f"RAM={hw.get('ram_gb')} GB  Python {hw['python']}  {hw['os']}")

    if not os.path.exists(MAIN_LOG):
        log("generating 1M log ...")
        generate(1_000_000, 42, MAIN_LOG)
    ensure_logs([lbl for lbl, _ in SIZES] if "sizes" in chosen else [])
    for label, _ in SIZES:
        if os.path.exists(log_path(label)):
            warm_cache(log_path(label))

    t0 = time.perf_counter()
    for name in chosen:
        globals()["exp_" + name](args.repeats)
    log(f"\nall experiments finished in {(time.perf_counter() - t0) / 60:.1f} min")


if __name__ == "__main__":
    main()
