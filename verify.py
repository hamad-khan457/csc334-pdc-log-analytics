"""
verify.py - prove that the parallel report EXACTLY equals the serial report  (Partner A)

    python verify.py                       (main log + all awkward inputs)
    python verify.py --skip-main           (awkward inputs only, takes seconds)

For every input it checks three things:
  1. EXACT:   the parallel JSON report == the serial JSON report, byte for byte,
              for many worker counts, chunk sizes (down to 1 byte!) and all
              three Pool modes, plus the threaded version and the split=lines design;
  2. COUNTED: lines_total == an independent count of lines in the file, so no
              line was lost or counted twice;
  3. KNOWN:   for generated logs, lines_malformed == the number the generator injected.

Awkward inputs (written to data/awkward/): empty file, one line, no final
newline, only a newline, fewer lines than workers, all lines malformed,
Windows CRLF endings, chunk boundaries exactly on line starts, one 1 MB line
much longer than a chunk, blank/whitespace lines, a prime number of lines.
Exit code 0 = everything matched, 1 = at least one mismatch.
"""

import argparse
import json
import os
import random
import sys
import time
from multiprocessing import Pool

from common import report_to_json
from gen_log import generate
from parallel import MODES, run_parallel
from serial import run_serial
from threaded import run_threaded

HERE = os.path.dirname(os.path.abspath(__file__))
AWK = os.path.join(HERE, "data", "awkward")
MAIN_LOG = os.path.join(HERE, "data", "access_1M.log")
WORKER_COUNTS = (1, 2, 3, 8)
CHUNK_SIZES = (1, 7, 64, 4096, None)      # None = the default chunk size
MAX_TASKS = 20_000                        # skip configs that would create more tasks than this


def count_lines(path):
    """Independent line count (does not use any of our code)."""
    with open(path, "rb") as f:
        data = f.read()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def valid_line(i):
    return (f'10.0.{i % 256}.{i % 250 + 1} [13/Dec/2026:{i % 24:02d}:{i % 60:02d}:{i * 7 % 60:02d}] '
            f'"GET /p{i % 13}" {(200, 404, 500)[i % 3]} {i % 997}').encode()


def fixed_width_line(i):
    """All these lines have exactly the same length, so chunk boundaries can be
    placed exactly on line starts."""
    return f'10.0.0.{i % 9 + 1} [13/Dec/2026:10:00:{i % 60:02d}] "GET /p{i % 10}" 200 {100 + i % 900}'.encode()


def build_awkward():
    """Write the awkward input files.  Returns [(name, path, extra_chunk_sizes, malformed_expected)]."""
    os.makedirs(AWK, exist_ok=True)
    rnd = random.Random(2026)
    cases = []

    def write(name, data, extra=(), expected_bad=None):
        path = os.path.join(AWK, name + ".log")
        with open(path, "wb") as f:
            f.write(data)
        cases.append((name, path, tuple(extra), expected_bad))

    write("empty_file", b"", expected_bad=0)
    write("one_line", valid_line(1) + b"\n", expected_bad=0)
    write("one_line_no_newline", valid_line(1), expected_bad=0)
    write("only_a_newline", b"\n", expected_bad=1)
    write("three_lines_8_workers", b"\n".join(valid_line(i) for i in range(3)) + b"\n", expected_bad=0)

    garbage = [b"", b"   ", b"\t", b"\r", b"\x00\x00", b"\xff\xfe\xfd", b"GET / 200", b"[13/Dec/2026:10:00:00]"]
    for _ in range(42):
        garbage.append(bytes(rnd.choice([b for b in range(256) if b != 10]) for _ in range(rnd.randint(1, 50))))
    write("all_malformed", b"\n".join(garbage) + b"\n", expected_bad=len(garbage))

    fw = [fixed_width_line(i) for i in range(200)]
    L = len(fw[0]) + 1                                  # line length incl. "\n"
    assert all(len(x) + 1 == L for x in fw)
    write("boundary_on_line_start", b"\n".join(fw) + b"\n", extra=(L, 3 * L, L - 1, L + 1), expected_bad=0)

    long_page = b"/" + b"x" * 1_000_000
    long_valid = f'10.0.0.1 [13/Dec/2026:12:00:00] "GET '.encode() + long_page + b'" 200 77'
    body = [valid_line(i) for i in range(20)] + [long_valid] + [valid_line(i) for i in range(20, 40)]
    body += [b"z" * 300_000] + [valid_line(i) for i in range(40, 45)]
    write("one_line_longer_than_chunks", b"\n".join(body) + b"\n", extra=(65_536, 250_000), expected_bad=1)

    mixed = []
    for i in range(300):
        mixed.append(valid_line(i) if i % 4 else rnd.choice([b"", b"   ", b"\t", b"\r", b" \r"]))
    write("blank_and_whitespace_lines", b"\n".join(mixed) + b"\n", expected_bad=75)

    for name, n, seed, kw in (("crlf_line_endings", 500, 7, {"crlf": True}),
                              ("no_final_newline", 503, 8, {"final_newline": False}),
                              ("prime_line_count", 10_007, 11, {"bad_rate": 0.05})):
        path = os.path.join(AWK, name + ".log")
        meta = generate(n, seed, path, **kw)
        cases.append((name, path, (), meta["malformed_injected"]))
    return cases


def check_file(name, path, extra_chunks, expected_bad, pools, log):
    """Run serial once, then parallel in many configurations.  Returns True if all match."""
    size = os.path.getsize(path)
    serial_report, _ = run_serial(path)
    want = report_to_json(serial_report)
    ok = True
    problems = []

    true_lines = count_lines(path)
    if serial_report["lines_total"] != true_lines:
        ok = False
        problems.append(f"serial counted {serial_report['lines_total']} lines, file has {true_lines}")
    if expected_bad is not None and serial_report["lines_malformed"] != expected_bad:
        ok = False
        problems.append(f"malformed {serial_report['lines_malformed']} != expected {expected_bad}")

    configs = []
    for w in WORKER_COUNTS:
        for cb in CHUNK_SIZES + extra_chunks:
            if cb is not None and size / cb > MAX_TASKS:
                continue
            configs.append((w, cb))
    runs = 0
    for k, (w, cb) in enumerate(configs):
        mode = MODES[k % len(MODES)]                   # rotate through map / imap_unordered / map_async
        report, _ = run_parallel(path, w, cb, mode, "bytes", pool=pools[w])
        runs += 1
        if report_to_json(report) != want:
            ok = False
            problems.append(f"MISMATCH workers={w} chunk={cb} mode={mode}")
    report, _ = run_parallel(path, 3, None, "map", "lines", pool=pools[3])
    runs += 1
    if report_to_json(report) != want:
        ok = False
        problems.append("MISMATCH split=lines")
    report, _ = run_threaded(path, 3)
    runs += 1
    if report_to_json(report) != want:
        ok = False
        problems.append("MISMATCH threaded")

    status = "PASS" if ok else "FAIL"
    log(f"  {status}  {name:<30} {size:>10,} B {true_lines:>8,} lines "
        f"{serial_report['lines_malformed']:>6,} malformed  {runs:>3} parallel runs identical"
        if ok else f"  {status}  {name}: " + "; ".join(problems))
    return ok


def check_main(log):
    """The 1M-line main log: a few realistic configurations, each a fresh Pool."""
    if not os.path.exists(MAIN_LOG):
        log(f"  SKIP  main log not found ({MAIN_LOG}); run gen_log.py first")
        return True
    with open(MAIN_LOG + ".meta.json") as f:
        meta = json.load(f)
    t = time.perf_counter()
    serial_report, ts = run_serial(MAIN_LOG)
    want = report_to_json(serial_report)
    log(f"  serial: {ts['total']:.2f}s, {serial_report['lines_total']:,} lines, "
        f"{serial_report['lines_malformed']:,} malformed (generator injected {meta['malformed_injected']:,})")
    ok = (serial_report["lines_total"] == count_lines(MAIN_LOG) == meta["lines"]
          and serial_report["lines_malformed"] == meta["malformed_injected"])
    log(f"  {'PASS' if ok else 'FAIL'}  line count and malformed count match the file and the generator")

    configs = [(4, None, "map", "bytes"), (8, 250_000, "imap_unordered", "bytes"),
               (3, 1_000_000, "map_async", "bytes"), (16, None, "map", "bytes"), (4, None, "map", "lines")]
    for w, cb, mode, split in configs:
        report, tp = run_parallel(MAIN_LOG, w, cb, mode, split)
        same = report_to_json(report) == want
        ok &= same
        log(f"  {'PASS' if same else 'FAIL'}  workers={w:<2} chunk={'auto' if cb is None else cb:<9} "
            f"mode={mode:<14} split={split:<5} {tp['total']:.2f}s  report identical: {same}")
    report, tt = run_threaded(MAIN_LOG, 4)
    same = report_to_json(report) == want
    ok &= same
    log(f"  {'PASS' if same else 'FAIL'}  threaded, 4 threads                                    "
        f"{tt['total']:.2f}s  report identical: {same}")
    log(f"  main log checks took {time.perf_counter() - t:.1f}s")
    return ok


def self_test():
    """Prove the verifier has teeth: break the boundary rule on purpose and
    check that the mismatch is detected.  Runs in a child process so the
    environment variable reaches both the parent code and the workers."""
    import subprocess
    env = dict(os.environ, LOGA_NAIVE_SPLIT="1")
    code = ("import os; from verify import *; from parallel import run_parallel; "
            "build_awkward(); p=os.path.join(AWK,'prime_line_count.log'); "
            "s=report_to_json(run_serial(p)[0]); "
            "r=report_to_json(run_parallel(p,4,4096)[0]); "
            "print('naive split detected as WRONG:', s!=r); raise SystemExit(0 if s!=r else 1)")
    res = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env)
    print("SELF-TEST", "PASSED: verify.py catches a broken chunk boundary" if res.returncode == 0
          else "FAILED: a broken split was NOT detected")
    sys.exit(res.returncode)


def main():
    ap = argparse.ArgumentParser(description="Verify parallel == serial, exactly.")
    ap.add_argument("--skip-main", action="store_true", help="only the awkward inputs")
    ap.add_argument("--self-test", action="store_true",
                    help="break the boundary rule on purpose and check that it is caught")
    args = ap.parse_args()
    if args.self_test:
        self_test()

    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    out_lines = []

    def log(msg):
        print(msg, flush=True)
        out_lines.append(msg)

    t0 = time.perf_counter()
    all_ok = True
    log("VERIFY: parallel report must equal the serial report exactly")
    log("-" * 100)
    log("Awkward inputs (every worker count x chunk size, chunks down to 1 byte):")
    cases = build_awkward()
    pools = {w: Pool(processes=w) for w in WORKER_COUNTS}
    try:
        for name, path, extra, bad in cases:
            all_ok &= check_file(name, path, extra, bad, pools, log)
    finally:
        for p in pools.values():
            p.close()
            p.join()

    if not args.skip_main:
        log("-" * 100)
        log("Main log (data/access_1M.log):")
        all_ok &= check_main(log)

    log("-" * 100)
    log(f"RESULT: {'ALL CHECKS PASSED' if all_ok else 'SOME CHECKS FAILED'}  ({time.perf_counter() - t0:.1f}s)")
    # the quick run (--skip-main) gets its own file, so it never overwrites the full proof
    name = "verify_output_quick.txt" if args.skip_main else "verify_output.txt"
    with open(os.path.join(HERE, "results", name), "w", encoding="utf-8") as f:
        f.write("\n".join(out_lines) + "\n")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
