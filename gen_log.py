"""
gen_log.py - generate a realistic synthetic web-server access log  (Partner A)

    python gen_log.py --lines 1000000 --seed 42 --out data/access_1M.log

The same --lines, --seed and options always give a byte-for-byte identical file,
on any PC, so the 54 MB log never has to be submitted: the command recreates it.

What makes it realistic:
  * traffic follows a university day (quiet at night, busy 09:00-16:00)
  * a few pages and a few clients are very popular (Zipf-like skew), most are rare
  * every page has its own typical response time (search and exports are slow)
  * status codes are mostly 200, with 304/301/404/403/500/503 mixed in, and a
    "maintenance window" at 02:00-03:59 that produces many 503 errors
  * timestamps are almost in order, with a little jitter (logs merged from servers)
  * about --bad-rate of the lines are damaged in 8 different ways (see BAD_KINDS)

Next to the log it writes <log>.meta.json with the number of malformed lines it
injected.  verify.py checks that the parser finds exactly that many.
"""

import argparse
import json
import os
import random
import time

from common import parse_line

DATE = "13/Dec/2026"
HOUR_WEIGHTS = [2, 1, 1, 1, 1, 2, 4, 8, 14, 20, 22, 22, 18, 20, 21, 19, 15, 11, 9, 8, 7, 6, 4, 3]
STATUS = [200, 304, 301, 404, 403, 500, 503]
STATUS_DAY = [84.0, 5.0, 2.0, 6.0, 1.0, 1.5, 0.5]     # normal hours
STATUS_NIGHT = [70.0, 4.0, 2.0, 6.0, 1.0, 2.0, 15.0]  # 02:00-03:59 maintenance window
BAD_KINDS = ["truncated", "missing_field", "bad_status", "bad_timestamp",
             "empty", "garbage_bytes", "bad_response_time", "two_lines_glued"]


def build_pages(rnd):
    """About 300 pages, each with a typical (base) response time in ms."""
    fixed = [("/", 40), ("/index.html", 35), ("/portal/login", 120), ("/portal/dashboard", 150),
             ("/library/search", 320), ("/timetable", 90), ("/results", 200),
             ("/api/reports/export", 900), ("/admissions/apply", 260), ("/news", 60),
             ("/static/css/main.css", 8), ("/static/js/app.js", 10), ("/favicon.ico", 5)]
    rest = []
    for dept in ("cs", "ee", "me", "bba", "math", "phy"):
        for n in range(1, 31):
            rest.append((f"/courses/{dept}{100 + n * 7}", rnd.randint(40, 140)))
    rest += [(f"/news/2026/{n}", rnd.randint(30, 90)) for n in range(1, 61)]
    rest += [(f"/api/v1/grades/{n}", rnd.randint(80, 400)) for n in range(1, 41)]
    rnd.shuffle(rest)
    return fixed + rest           # list position = popularity rank


def build_clients(rnd, count=5000):
    ips, seen = [], set()
    while len(ips) < count:
        ip = f"10.{rnd.randint(0, 40)}.{rnd.randint(0, 255)}.{rnd.randint(1, 254)}"
        if ip not in seen:
            seen.add(ip)
            ips.append(ip)
    return ips


def zipf_cum_weights(n, s):
    """Cumulative weights 1/(rank+1)^s - a few items get most of the traffic."""
    total, cum = 0.0, []
    for i in range(n):
        total += 1.0 / (i + 1) ** s
        cum.append(total)
    return cum


def make_malformed(rnd, good, other):
    """Return a damaged version of the valid line `good` (bytes, no newline)."""
    kind = rnd.choice(BAD_KINDS)
    client, stamp, method, page, status, ms = good.split(b" ")
    if kind == "truncated":                       # line cut off before the status field
        cut = rnd.randint(1, good.index(b'" '))
        return good[:cut]
    if kind == "missing_field":                   # status field missing -> 5 fields
        return b" ".join([client, stamp, method, page, ms])
    if kind == "bad_status":
        return b" ".join([client, stamp, method, page, rnd.choice([b"2x0", b"-", b"20", b"9999", b"abc"]), ms])
    if kind == "bad_timestamp":
        bad = rnd.choice([b"[13/Dec/2026:25:10:00]", b"[13/Dec/2026:10:61:00]",
                          b"[--/---/----:--:--:--]", b"[]"])
        return b" ".join([client, bad, method, page, status, ms])
    if kind == "empty":
        return rnd.choice([b"", b"   ", b"\t"])
    if kind == "garbage_bytes":                   # random bytes, may include \r, \x00, invalid UTF-8
        return bytes(rnd.choice([b for b in range(256) if b != 10]) for _ in range(rnd.randint(1, 60)))
    if kind == "bad_response_time":
        return b" ".join([client, stamp, method, page, status, rnd.choice([b"fast", b"-1", b"1.5", b"NaN"])])
    return good + b" " + other                    # two_lines_glued: a lost newline -> 12 fields


def generate(n_lines, seed, out_path, bad_rate=0.01, crlf=False, final_newline=True):
    rnd = random.Random(seed)
    pages = build_pages(rnd)
    page_cw = zipf_cum_weights(len(pages), 1.05)
    clients = build_clients(rnd)
    client_cw = zipf_cum_weights(len(clients), 0.9)

    # timestamps: draw an hour by the daily traffic shape, a random second in it,
    # sort them (logs are time-ordered) and add a small jitter (several servers)
    hours = rnd.choices(range(24), weights=HOUR_WEIGHTS, k=n_lines)
    seconds = sorted(h * 3600 + rnd.randrange(3600) for h in hours)
    page_idx = rnd.choices(range(len(pages)), cum_weights=page_cw, k=n_lines)
    client_pick = rnd.choices(clients, cum_weights=client_cw, k=n_lines)

    newline = b"\r\n" if crlf else b"\n"
    malformed = 0
    batch = []
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "wb") as f:
        for i in range(n_lines):
            sec = min(86399, max(0, seconds[i] + rnd.randint(-5, 5)))
            hour = sec // 3600
            path, base_ms = pages[page_idx[i]]
            status = rnd.choices(STATUS, weights=STATUS_NIGHT if 2 <= hour <= 3 else STATUS_DAY)[0]
            method = "POST" if path.startswith(("/portal/login", "/admissions", "/api/reports")) and rnd.random() < 0.5 else "GET"
            ms = max(1, int(base_ms * rnd.lognormvariate(0.0, 0.5) * (3 if status >= 500 else 1)))
            line = (f"{client_pick[i]} [{DATE}:{hour:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}] "
                    f'"{method} {path}" {status} {ms}').encode()

            if rnd.random() < bad_rate:
                other = f'{client_pick[i]} [{DATE}:00:00:00] "GET /" 200 5'.encode()
                bad = make_malformed(rnd, line, other)
                while parse_line(bad) is not None:      # guarantee: injected == truly malformed
                    bad = make_malformed(rnd, line, other)
                line = bad
                malformed += 1

            batch.append(line)
            if len(batch) == 100_000:
                f.write(newline.join(batch) + newline)
                batch = []
        if batch:
            f.write(newline.join(batch) + (newline if final_newline else b""))
        elif n_lines and not final_newline:
            # the last batch was already written with a newline: remove it
            f.seek(-len(newline), os.SEEK_END)
            f.truncate()

    meta = {"lines": n_lines, "seed": seed, "bad_rate": bad_rate, "malformed_injected": malformed,
            "crlf": crlf, "final_newline": final_newline, "bytes": os.path.getsize(out_path)}
    with open(out_path + ".meta.json", "w") as f:
        json.dump(meta, f, indent=2)
    return meta


def main():
    ap = argparse.ArgumentParser(description="Generate a synthetic access log.")
    ap.add_argument("--lines", type=int, default=1_000_000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--bad-rate", type=float, default=0.01, help="share of malformed lines (default 0.01)")
    ap.add_argument("--out", default="data/access_1M.log")
    ap.add_argument("--crlf", action="store_true", help="Windows line endings")
    ap.add_argument("--no-final-newline", action="store_true")
    args = ap.parse_args()

    t0 = time.perf_counter()
    meta = generate(args.lines, args.seed, args.out, args.bad_rate, args.crlf, not args.no_final_newline)
    print(f"wrote {args.out}: {meta['lines']:,} lines, {meta['bytes'] / 1e6:.1f} MB, "
          f"{meta['malformed_injected']:,} malformed, seed {args.seed}, "
          f"{time.perf_counter() - t0:.1f} s")


if __name__ == "__main__":
    main()
