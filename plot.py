"""
plot.py - draw the benchmark charts from results/*.csv  (Partner A)

    python plot.py          -> results/*.png

Charts:
  speedup_workers.png      speed-up and efficiency vs number of workers (with the ideal line)
  speedup_sizes.png        speed-up vs problem size for 2, 4 and 8 workers
  chunks.png               run time vs chunk size for 2, 4 and 8 workers
  breakdown.png            where the time goes (setup, read, parse, transfer, merge, report, idle)
  cpu_work.png             total parse CPU time vs p (shows cores slowing down under load)
  threads_vs_processes.png the GIL experiment
  modes_split.png          map vs imap_unordered vs map_async, and byte-range vs raw-line split
"""

import csv
import json
import os

import matplotlib
matplotlib.use("Agg")                     # draw to files, no window needed
import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
RES = os.path.join(HERE, "results")

# Categorical colours, always used in this fixed order (colour-blind-safe order)
C = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
INK, INK2, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"

plt.rcParams.update({
    "font.family": ["Segoe UI", "DejaVu Sans", "sans-serif"], "font.size": 10,
    "text.color": INK, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK2,
    "axes.edgecolor": AXIS, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False, "axes.axisbelow": True,
    "legend.frameon": False, "figure.dpi": 110, "savefig.dpi": 160, "savefig.bbox": "tight",
    "lines.linewidth": 2, "lines.markersize": 7,
})


def read(name):
    path = os.path.join(RES, name + ".csv")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return list(csv.DictReader(f))


def hw_caption():
    try:
        with open(os.path.join(RES, "hardware.json")) as f:
            h = json.load(f)
        return (f"{h.get('cpu', '?')}, {h.get('cores', '?')} cores / {h.get('logical_cpus')} threads, "
                f"{h.get('ram_gb', '?')} GB RAM, Python {h['python']} - median of {h.get('repeats', 5)} runs")
    except OSError:
        return ""


def finish(fig, name, title, caption_y=-0.06):
    fig.suptitle(title, x=0.01, ha="left", fontsize=12, fontweight="bold")
    fig.text(0.01, caption_y, hw_caption(), fontsize=8, color=INK2, ha="left")
    fig.savefig(os.path.join(RES, name))
    plt.close(fig)
    print("wrote results/" + name)


def plot_workers():
    rows = read("workers")
    if not rows:
        return
    par = [r for r in rows if int(r["p"]) > 0]
    p = [int(r["p"]) for r in par]
    s = [float(r["speedup"]) for r in par]
    e = [float(r["efficiency"]) for r in par]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 4))
    for ax in (a1, a2):
        ax.axvspan(4.5, max(p) + 0.5, color="#f3f3f3", zorder=0)
        ax.set_xlabel("worker processes (p)")
        ax.set_xticks(p)
        ax.set_xlim(0.5, max(p) + 0.5)
    a1.plot([1, max(p)], [1, max(p)], ls="--", lw=1, color=AXIS, label="ideal (S = p)")
    a1.plot(p, s, "o-", color=C[0], label="measured")
    a1.set_ylim(0, 8.5)
    a1.set_ylabel("speed-up S = T_serial / T_parallel")
    best = max(range(len(s)), key=lambda i: s[i])
    a1.annotate(f"best {s[best]:.2f}x at p={p[best]}", (p[best], s[best]), textcoords="offset points",
                xytext=(0, 10), ha="center", fontsize=9)
    a1.text(max(p) - 0.2, 7.9, "beyond 4 physical cores\n(hyper-threads only)", ha="right", va="top",
            fontsize=8, color=INK2)
    a1.legend(loc="upper left")
    a2.plot(p, e, "o-", color=C[0])
    a2.set_ylim(0, 1.15)
    a2.set_ylabel("efficiency E = S / p")
    finish(fig, "speedup_workers.png", "Speed-up and efficiency vs number of workers (1M lines)")


def plot_sizes():
    rows = read("sizes")
    if not rows:
        return
    labels = []
    for r in rows:
        if r["label"] not in labels:
            labels.append(r["label"])
    fig, ax = plt.subplots(figsize=(6.5, 4))
    for i, p in enumerate((2, 4, 8)):
        ys = [float(r["speedup"]) for lbl in labels for r in rows if r["label"] == lbl and int(r["p"]) == p]
        ax.plot(range(len(labels)), ys, "o-", color=C[i], label=f"{p} workers")

    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels([f"{lbl} lines" for lbl in labels])
    ax.set_xlim(-0.3, len(labels) - 0.3)
    ax.set_ylim(0, None)
    ax.set_ylabel("speed-up vs serial")
    ax.legend(loc="lower right")
    finish(fig, "speedup_sizes.png", "Speed-up vs problem size")


def plot_chunks():
    rows = read("chunks")
    if not rows:
        return
    chunks = []
    for r in rows:
        if r["chunk"] not in chunks:
            chunks.append(r["chunk"])
    fig, ax = plt.subplots(figsize=(7.5, 4))
    for i, p in enumerate((2, 4, 8)):
        ys = [float(r["median_s"]) for c in chunks for r in rows if r["chunk"] == c and int(r["p"]) == p]
        ax.plot(range(len(chunks)), ys, "o-", color=C[i], label=f"{p} workers")
    ax.set_xticks(range(len(chunks)))
    ax.set_xticklabels(chunks)
    ax.set_xlabel("chunk size (auto = file size / (4 x workers))")
    ax.set_ylabel("run time (s)")
    ax.set_ylim(0, None)
    ax.legend()
    finish(fig, "chunks.png", "Run time vs chunk size (1M lines, Pool.map)")


def plot_breakdown():
    rows = read("breakdown")
    if not rows:
        return
    parts = ["setup", "read", "parse", "transfer", "merge", "report", "other"]
    names = {"setup": "process start/stop", "read": "read file", "parse": "parse lines",
             "transfer": "pickle transfer", "merge": "merge", "report": "build report",
             "other": "idle / waiting / IPC"}
    keep = [r for r in rows if r["config"] in ("serial", "p=1", "p=2", "p=4", "p=8", "p=16")]
    fig, ax = plt.subplots(figsize=(9, 3.8))
    y = range(len(keep))
    left = [0.0] * len(keep)
    for i, part in enumerate(parts):
        w = [float(r[part]) for r in keep]
        ax.barh(y, w, left=left, color=C[i], edgecolor="white", linewidth=1.5, height=0.6, label=names[part])
        left = [a + b for a, b in zip(left, w)]
    for yi, r in zip(y, keep):
        ax.text(float(r["total"]) + 0.1, yi, f"{float(r['total']):.2f} s total", va="center", fontsize=9)
    ax.set_yticks(list(y))
    ax.set_yticklabels([r["config"] for r in keep])
    ax.invert_yaxis()
    ax.set_xlabel("seconds (worker stages = average per worker)")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, max(float(r["total"]) for r in keep) * 1.2)
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.2), fontsize=9)
    finish(fig, "breakdown.png", "Where the time goes: serial vs p worker processes (1M lines)", caption_y=-0.24)


def plot_cpu_work():
    """Total CPU-seconds spent parsing = p x (parse time per worker).
    If cores were independent this would stay flat at the p=1 value; it grows
    because each core gets slower when more cores are busy (power/heat limit,
    shared cache and memory, and hyper-threads sharing one core)."""
    rows = read("breakdown")
    if not rows:
        return
    par = [r for r in rows if r["config"].startswith("p=")]
    ps = [int(r["config"][2:]) for r in par]
    work = [p * float(r["parse"]) for p, r in zip(ps, par)]
    base = work[0]
    fig, ax = plt.subplots(figsize=(7.5, 4))
    bars = ax.bar(range(len(ps)), work, 0.6, color=C[0])
    ax.bar_label(bars, labels=[f"{w / base:.2f}x" for w in work], fontsize=8, padding=2)
    ax.axhline(base, color=INK2, lw=1, ls="--", label="parse work with 1 worker (no slow-down)")
    ax.legend(loc="upper left", fontsize=8)
    ax.axvline(ps.index(4) + 0.5, color=AXIS, lw=1)
    ax.text(ps.index(4) + 0.6, max(work) * 1.1, "more workers than physical cores ->", fontsize=8,
            color=INK2, va="bottom")
    ax.set_xticks(range(len(ps)))
    ax.set_xticklabels([f"p={p}" for p in ps])
    ax.set_ylabel("total parse CPU time (s)")
    ax.set_ylim(0, max(work) * 1.22)
    ax.grid(axis="x", visible=False)
    finish(fig, "cpu_work.png", "Total parsing work grows with p: each core slows down when more are busy")


def plot_threads():
    rows = read("threads")
    if not rows:
        return
    ps = sorted({int(r["p"]) for r in rows})
    fig, ax = plt.subplots(figsize=(6.5, 4))
    wdt = 0.38
    for i, kind in enumerate(("threads", "processes")):
        ys = [float(r["speedup"]) for p in ps for r in rows if int(r["p"]) == p and r["kind"] == kind]
        xs = [k + (i - 0.5) * wdt for k in range(len(ps))]
        bars = ax.bar(xs, ys, wdt - 0.03, color=C[i], label=kind)
        ax.bar_label(bars, fmt="%.2fx", fontsize=8, padding=2)
    ax.axhline(1, color=INK2, lw=1, ls="--", label="serial = 1x")
    ax.set_xticks(range(len(ps)))
    ax.set_xticklabels([f"p={p}" for p in ps])
    ax.set_ylabel("speed-up vs serial")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left")
    finish(fig, "threads_vs_processes.png", "Threads vs processes on the same job (1M lines)")


def plot_modes_split():
    modes, split = read("modes"), read("split")
    if not modes or not split:
        return
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(10, 4), sharey=True)
    for ax, rows, key, series in ((a1, modes, "mode", ("map", "imap_unordered", "map_async")),
                                  (a2, split, "split", ("bytes", "lines"))):
        ps = sorted({int(r["p"]) for r in rows})
        wdt = 0.8 / len(series)
        for i, sname in enumerate(series):
            ys = [float(r["median_s"]) for p in ps for r in rows if int(r["p"]) == p and r[key] == sname]
            xs = [k + (i - (len(series) - 1) / 2) * wdt for k in range(len(ps))]
            label = {"bytes": "byte ranges (workers read)", "lines": "raw lines (parent reads + sends)"}.get(sname, sname)
            bars = ax.bar(xs, ys, wdt - 0.03, color=C[i], label=label)
            ax.bar_label(bars, fmt="%.2f", fontsize=8, padding=2)
        ax.set_xticks(range(len(ps)))
        ax.set_xticklabels([f"p={p}" for p in ps])
        ax.grid(axis="x", visible=False)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.1), ncol=len(series), fontsize=8)
    a1.set_ylabel("run time (s)")
    a1.set_title("Pool.map vs imap_unordered vs map_async", fontsize=10, loc="left")
    a2.set_title("How the file is split", fontsize=10, loc="left")
    finish(fig, "modes_split.png", "Pool methods and split strategy (1M lines)", caption_y=-0.12)


if __name__ == "__main__":
    plot_workers()
    plot_sizes()
    plot_chunks()
    plot_breakdown()
    plot_cpu_work()
    plot_threads()
    plot_modes_split()
