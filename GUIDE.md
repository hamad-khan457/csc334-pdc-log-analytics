# GUIDE: how this project works, file by file

This guide is for you and your partner. It explains what every file does, how the pieces fit together, why each design decision was made, and what the measurements mean. That is everything the viva can ask about. Read it once from top to bottom, then use sections 9–11 to revise.

**Contents**
1. [The problem in one picture](#1-the-problem-in-one-picture)
2. [Architecture: the files and how they depend on each other](#2-architecture-the-files-and-how-they-depend-on-each-other)
3. [The serial pipeline](#3-the-serial-pipeline)
4. [The parallel pipeline](#4-the-parallel-pipeline)
5. [The chunk boundary rule (the heart of the project)](#5-the-chunk-boundary-rule-the-heart-of-the-project)
6. [One parallel run, step by step (sequence diagram)](#6-one-parallel-run-step-by-step-sequence-diagram)
7. [The data structures](#7-the-data-structures)
8. [File-by-file walkthrough](#8-file-by-file-walkthrough)
9. [How correctness is proven](#9-how-correctness-is-proven)
10. [How the measurements work](#10-how-the-measurements-work)
11. [Results and what they mean](#11-results-and-what-they-mean)
12. [Viva questions with answers](#12-viva-questions-with-answers)
13. [The 5-minute demo](#13-the-5-minute-demo)
14. [Glossary](#14-glossary)

---

## 1. The problem in one picture

Abstract view: what goes in, what comes out.

```
                 +-------------------------------------------------+
 access log      |                 LOG ANALYSER                    |      morning report
 (1M+ lines,     |                                                 |     (JSON + terminal)
  ~1% damaged)   |   parse every line  ->  count  ->  rank         |
 --------------->|                                                 |------------------>
                 |   must be: FAST      (use all CPU cores)        |   - top pages
 10.0.3.17 [13/  |            COMPLETE  (no line lost/doubled)     |   - error rate / hour
 Dec/2026:08:15  |            EXACT     (== serial, byte for byte) |   - busiest clients
 :42] "GET /x"   |            ROBUST    (bad lines never crash it) |   - slowest endpoints
 200 184         |                                                 |   - malformed count
                 +-------------------------------------------------+
```

The four demands pull against each other. That's the "complex problem":

| Demand | What it conflicts with |
|---|---|
| Fast: more workers | Every worker costs start-up time, and its results must be sent back and merged |
| Complete: no line lost at a chunk edge | Simple "cut the file into equal pieces" code cuts lines in half |
| Exact: identical to serial | Workers finish in any order, and floating-point sums depend on order |
| Robust: skip damaged lines | Every validity check costs parsing time |

How we satisfy all four is the story of this guide.

---

## 2. Architecture: the files and how they depend on each other

```
                          +--------------------------------------+
                          |              common.py               |
                          |  split_lines   parse_line            |
                          |  new_summary   add_lines             |   "the definition of
                          |  merge_summaries  build_report       |    the correct answer"
                          |  report_to_json   format_report      |
                          +------------------+-------------------+
                 imports        |       |        |         |        imports
        +-----------------------+       |        |         +--------------------+
        |                               |        |                              |
 +------v------+                 +------v-----+  |                       +------v------+
 | gen_log.py  |                 | serial.py  |  |                       | parallel.py |
 | makes the   |                 | baseline   |  |                       | Pool of     |
 | test logs   |                 | 1 process  |  |                       | processes   |
 +------+------+                 +------+-----+  |                       +------+------+
        |                               |        |                              |
        |                               |  +-----v-------+                      |
        |                               |  | threaded.py |<---------------------+
        |                               |  | same chunks,|  reuses chunking and
        |                               |  | threads     |  _summarize_range()
        |                               |  +-----+-------+
        |                               |        |
        v                               v        v                              v
 +------------------------------------------------------------------------------------+
 |  verify.py  : runs serial + parallel + threaded on many inputs and compares        |
 |               the JSON text exactly (plus a self-test that breaks parallel.py)    |
 |  bench.py   : runs serial / parallel / threaded 5x each, writes results/*.csv      |
 +---------------------------------------+--------------------------------------------+
                                         |
                                  +------v------+
                                  |   plot.py   |  results/*.csv  ->  results/*.png
                                  +-------------+

 run_all.bat / run_all.sh : runs everything above in order
```

**The single most important architectural decision:** everything that defines the answer lives in `common.py`. The serial and parallel versions don't have their own parsers. They call the same `parse_line`, `add_lines` and `build_report`. The only thing that differs is how the work is divided. So if the parallel report differs from the serial one, the fault can only be in the splitting or the merging, and those are exactly what `verify.py` attacks.

**Folders**

```
log_analytics/
  *.py                code
  data/               generated logs (not committed; recreate with the seed)
     awkward/         small tricky test files written by verify.py
  reports/            report_serial.json, report_parallel.json, report_threaded.json
  results/            benchmark CSVs, charts (PNG), verify_output.txt, hardware.json
```

---

## 3. The serial pipeline

`serial.py` does four steps in one process:

```
  disk                                one CPU core
 +------+   read whole    +--------------------------+   +-----------+   +-----------+
 | .log |---------------->| split_lines(): bytes ->  |-->| add_lines |-->|  build_   |--> report
 +------+   file (bytes)  | list of lines (on "\n")  |   | parse +   |   |  report   |
                          +--------------------------+   | count     |   | sort/rank |
     t_read (incl. split) ^                              +-----------+   +-----------+
                                                          t_parse  (~95% of the time!)
```

Parsing is about 95% of the serial time (5.29 of 5.55 s), and reading plus splitting is only about 5%. That one fact decides the whole design. The work worth parallelising is the parsing, not the reading.

---

## 4. The parallel pipeline

`parallel.py` does a split, map, merge (map-reduce) over byte ranges.

```
                               PARENT PROCESS
   +---------------------------------------------------------------------------+
   | 1. size = os.path.getsize(log)          (the parent does NOT read the file)|
   | 2. chunks = (0,c) (c,2c) (2c,3c) ...    c = size / (4 x workers) by default |
   | 3. tasks  = [(path, start, end), ...]   each task is ~60 bytes             |
   +------------------------------+--------------------------------------------+
                                  |  Pool.map / imap_unordered / map_async
            +---------------------+-----------+-----------------+
            v                     v           v                 v
   +----------------+  +----------------+  +----------------+  +----------------+
   |   WORKER 1     |  |   WORKER 2     |  |   WORKER 3     |  |   WORKER 4     |
   | open file      |  | open file      |  | open file      |  | open file      |
   | seek(start)    |  | seek(start)    |  | seek(start)    |  | seek(start)    |
   | align to lines |  | align to lines |  | align to lines |  | align to lines |
   | parse + count  |  | parse + count  |  | parse + count  |  | parse + count  |
   | pickle summary |  | pickle summary |  | pickle summary |  | pickle summary |
   +-------+--------+  +-------+--------+  +-------+--------+  +-------+--------+
           |  ~150 KB summary  |                   |                   |
           +---------+---------+---------+---------+-------------------+
                     v  (results come back through a pipe)
   +---------------------------------------------------------------------------+
   | 4. unpickle each summary and merge_summaries(total, part)  (+, min, max)  |
   | 5. build_report(total)  ->  exactly the same code as serial.py            |
   +---------------------------------------------------------------------------+
```

Why this shape and not another:

| Decision | Choice | Rejected alternative, and why |
|---|---|---|
| What is sent to a worker? | A tiny `(path, start, end)` | Sending the raw lines (`--split lines`) makes the parent read and split everything serially, then pickle about 62 MB through pipes. We measured it as slower (section 11). |
| What comes back? | A small summary of counts | Returning parsed records would send about a million objects back. A summary is about 1,000 times smaller. |
| How many chunks? | 4 per worker by default | 1 per worker means one slow chunk leaves the others idle. Thousands of tiny chunks multiply the per-task overhead. Measured in the chunks experiment. |
| How to merge? | `+` for counts, `min`/`max` for first and last time | Merging is order-independent, so `imap_unordered` is safe and the result is exact. |

---

## 5. The chunk boundary rule (the heart of the project)

Byte ranges are cut without looking at the data, so a boundary almost always lands in the middle of a line:

```
 file bytes:   L1........\n L2..........\n L3.......\n L4.........\n L5....\n
 chunk A:      [0 ------------------------ 30)
 chunk B:                                  [30 ---------------------- 60)
                                       ^ boundary falls INSIDE L3
```

**Rule: a line belongs to the chunk in which it STARTS.**

```
 chunk A  owns L1, L2, L3  (L3 starts inside A; A reads past 30 to finish it)
 chunk B  owns L4, L5      (B skips the tail of L3, which is A's)

 Worker for chunk B, step by step (read_chunk in parallel.py):

   seek(start - 1)           look at the byte just before the chunk
   readline()                throw away the rest of that line
                             - if byte start-1 was "\n", this reads only "\n"
                               and we are exactly at a line start (nothing lost)
   pos = tell()
   if pos >= end: return b""     no line STARTS in this chunk (a very long line
                                 covers it completely - that line is someone else's)
   data = read(end - pos)        the body of the chunk
   if data does not end in "\n":
       data += readline()        finish the last line, which crosses `end`
```

Why this is correct for every chunk size: each line has exactly one start byte, and that byte lies in exactly one chunk. So each line is taken by exactly one worker. `verify.py` checks this with chunks as small as 1 byte, and with a 1 MB line far longer than any chunk.

Why the file is opened in **binary** mode (`"rb"`): in text mode, Windows turns `\r\n` into `\n`, so byte positions from `seek()` and `tell()` no longer match the data you read. In binary mode a byte is a byte.

---

## 6. One parallel run, step by step (sequence diagram)

`run_parallel(path, workers=4)` with `mode="map"`:

```
 Parent                         Pool (4 worker processes)                 OS / disk
   |                                    |                                     |
   |-- Pool(processes=4) -------------->| spawn 4 python.exe                  |
   |   (pool_start)                     | each imports parallel.py            |
   |                                    | (Windows "spawn": why the           |
   |                                    |  __main__ guard is needed)          |
   |-- make_chunks(size, c) (plan)      |                                     |
   |-- pool.map(summarize_chunk,        |                                     |
   |            tasks, chunksize=1) --->| task 1 -> W1, task 2 -> W2 ...      |
   |                                    |  W1: open, seek, read ------------->| (from cache)
   |                                    |  W1: parse + count (worker_parse)   |
   |                                    |  W1: pickle.dumps (worker_serialize)|
   |                                    |  W1 takes the next free task ...    |
   |<--- all results, in task order ----|                                     |
   |-- pickle.loads each (deserialize)  |                                     |
   |-- merge_summaries (merge)          |                                     |
   |-- pool.close(); pool.join() ------>| workers exit (pool_stop)            |
   |-- build_report (report)            |                                     |
   v                                    v                                     v
```

The three Pool modes differ only in **when the parent gets the results**:

| Mode | Behaviour | Effect here |
|---|---|---|
| `pool.map` | Blocks until all tasks finish, then returns the results in task order | Merging starts only after the last worker finishes |
| `pool.imap_unordered` | An iterator that yields each result as soon as any worker finishes it | The parent merges while workers are still parsing (overlap). Order changes, which is safe because the merge is order-independent. |
| `pool.map_async` | Returns at once with an `AsyncResult`. `.get()` waits | Same timing as `map`. The parent could do other work before `.get()`. |

`chunksize=1` tells the Pool to hand out our chunks one at a time. We already decide the granularity ourselves with the chunk size, so we don't let Pool batch our tasks again.

---

## 7. The data structures

**A summary** (what one worker returns, from `new_summary()` in `common.py`):

```
 summary = {
   "lines": 250000, "valid": 247600, "malformed": 2400,
   "pages":   { b"/index.html": [21610, 902331],    <- [requests, total_ms]
                b"/library/search": [8230, 2650110], ... },        (~300 keys)
   "clients": { b"10.0.100.94": [17690, 6, 21599],  <- [requests, first_sec, last_sec]
                ... },                                            (~5000 keys)
   "status":  { 200: 208000, 404: 14900, 503: 1200, ... },
   "hour_requests": [24 ints],
   "hour_errors":   [24 ints]        <- status >= 400
 }
```

Only ints, lists and dicts, so pickling is fast and about 120–150 KB per chunk. Its size doesn't grow with the number of lines (only with the number of distinct pages and clients). That's why "return a summary, not raw lines" scales.

**Why exactness is guaranteed:**

```
  integer +  : (a + b) + c == a + (b + c)       always true for ints
  min / max  : min(min(a,b),c) == min(a,min(b,c))
  float +    : (0.1 + 0.2) + 0.3 != 0.1 + (0.2 + 0.3)    <- avoided on purpose
```

Response times are added as **integer milliseconds**. The one division (average time per page) happens once, in `build_report`, on totals that are identical in both versions. Every ranking is sorted by `(value, name)`, so ties are broken the same way every time. The result is that parallel and serial produce the same JSON text, and the tolerance is **zero**.

**The report** (`build_report`): `lines_total/valid/malformed`, `top_pages`, `error_rate_per_hour` (24 rows), `busiest_clients` with first and last seen, `slowest_endpoints` (pages with at least 20 requests, by average ms), `status_codes`.

---

## 8. File-by-file walkthrough

### `common.py`: the shared definition of the answer

| Function | What it does | Why it matters |
|---|---|---|
| `split_lines(data)` | `data.split(b"\n")`, then drops the empty piece after a final newline | Splits only on `\n`. Python's `splitlines()` would also split on a lone `\r`, which garbage lines contain, and then a chunk-by-chunk split could differ from a whole-file split. |
| `parse_line(line)` | Applies 7 rules and returns `(client, second, page, status, ms)` or `None` | **This is the agreed definition of "malformed".** Works on bytes, so invalid UTF-8 can't raise an exception. |
| `new_summary()` | An empty summary | |
| `add_lines(summary, lines)` | The hot loop: parse, then update the dict counters | About 95% of all run time is spent here |
| `merge_summaries(total, part)` | `+` on counts, `min`/`max` on first and last time | Order-independent, so the result is exact with any merge order |
| `build_report(summary)` | Sorts, ranks and computes rates and averages | Ties broken by name, so the output is deterministic |
| `report_to_json` / `save_report` | Canonical JSON text | `verify.py` compares these strings |
| `format_report` | A short terminal version for the demo | |

The 7 malformed-line rules: exactly 6 fields; the client is 4 dot-separated numbers; the timestamp is `[DD/Mon/YYYY:HH:MM:SS]` with a valid hour, minute and second; the method is `"` followed by capitals; the page starts with `/` and ends with `"`; the status is 3 digits from 100 to 599; the response time is digits only.

### `gen_log.py`: the test data

- **A realistic shape.** Traffic follows a university day (`HOUR_WEIGHTS`). Popularity is skewed with Zipf weights, so `/` is huge and most pages are rare. Each page has its own base latency (`/api/reports/export` is slow). Times are sorted, then jittered by ±5 s, as if merged from several servers.
- **A maintenance window** at 02:00–03:59 with many 503 errors, so the error-rate-per-hour report has something real to find.
- **8 kinds of damaged line:** truncated, missing field, bad status, bad timestamp, empty, random garbage bytes, bad response time, two lines glued together. Each injected line is re-checked with `parse_line` until it's really malformed. So the meta file's `malformed_injected` is an exact expected value, which `verify.py` checks.
- **Determinism.** Everything comes from one `random.Random(seed)`, so the same seed always gives a byte-identical file.
- Speed: it writes in batches of 100,000 lines with `b"\n".join(...)`, at about 20 s per million lines.

### `serial.py`: the baseline

`run_serial(path)` reads the file, calls `split_lines`, `add_lines` and `build_report`, and returns `(report, timings)`. The timings are read, parse, report and total. It's the reference answer and the `T_serial` in every speed-up figure.

### `parallel.py`: the parallel version

| Piece | Role |
|---|---|
| `default_chunk_bytes`, `make_chunks` | Plans the byte ranges: `ceil(size / (workers x 4))` by default |
| `read_chunk(f, start, end)` | **The boundary rule** (section 5) |
| `_summarize_range(path, start, end)` | Opens the file, `read_chunk`, `split_lines`, `add_lines`, and times read and parse. Shared with `threaded.py`. |
| `summarize_chunk(task)` | **The worker function.** Calls `_summarize_range`, then `pickle.dumps` the summary itself so the transfer cost can be timed, and returns `(blob, stats)` |
| `summarize_line_list(lines)` | Worker for the rejected `--split lines` design |
| `run_parallel(...)` | Creates the Pool, plans the tasks, runs one of the 3 modes, unpickles and merges, closes the Pool, builds the report, and computes the time breakdown and load imbalance |
| `NAIVE_SPLIT` | Test hook only: `verify.py --self-test` sets an environment variable that switches the boundary rule off, to prove the verifier would catch it |

Lab 6 patterns used: `Pool(processes=n)`, `map` / `map_async` / `imap_unordered`, `cpu_count()`, `time.perf_counter()`, and the `if __name__ == "__main__":` guard. We call `pool.close()` and `pool.join()` explicitly instead of `with Pool(...)` for two reasons. `with` calls `terminate()` on exit, and we want a clean shutdown whose time we can measure.

**Windows note: spawn.** Windows has no `fork()`. Every worker is a fresh `python.exe` that re-imports our module. That's why the worker function must be at the top level of the module, why the `__main__` guard is mandatory, and why starting and stopping a Pool costs 0.03 s (p=1) to 0.33 s (p=16), which is part of our serial overhead.

### `threaded.py`: the GIL experiment

The same chunks and the same `_summarize_range`, run with `ThreadPoolExecutor` (the Lab 5 style), with no pickling needed. The GIL lets only one thread run Python bytecode at a time. Parsing is pure Python, so the threads take turns instead of running in parallel. The result is a speed-up of 1× or below, because the threads also fight over the GIL.

### `verify.py`: the proof

See section 9.

### `bench.py`: the measurements

See section 10. It has 7 experiments, each written to `results/<name>.csv`, plus `bench_log.txt` and `hardware.json`.

### `plot.py`: the charts

Reads the CSVs and writes 6 PNGs to `results/`. Colours come in a fixed colour-blind-safe order, each chart has one y-axis, and the hardware is stated under every chart.

### `run_all.bat` / `run_all.sh`

The whole project in one command: generate, serial, parallel, verify, self-test, bench, plot.

---

## 9. How correctness is proven

```
                         +------------------+
          input log ---->|   serial.py      |----> JSON text S  (the reference)
              |          +------------------+
              |          +------------------+
              +--------->| parallel.py      |----> JSON text P1, P2, ... Pn
              |          | x workers 1,2,3,8|
              |          | x chunk 1,7,64,  |        check 1:  Pi == S  (byte for byte)
              |          |   4096 B, auto   |        check 2:  lines_total == count of "\n"
              |          | x map / imap_un- |                  in the file (independent)
              |          |   ordered/async  |        check 3:  lines_malformed == number the
              |          | + split=lines    |                  generator injected
              |          | + threaded       |
              |          +------------------+
```

**The 12 awkward inputs** (`data/awkward/`, rebuilt on every run):

| Input | What could go wrong |
|---|---|
| `empty_file` (0 bytes) | Zero chunks: does the merge of nothing still give a valid report? |
| `one_line`, `one_line_no_newline` | The last line has no `\n` |
| `only_a_newline` | One empty line must count as 1 malformed line, not 0 lines |
| `three_lines_8_workers` | More workers than lines: most workers get nothing |
| `all_malformed` | Garbage bytes, `\x00`, invalid UTF-8, lone `\r`: nothing may crash |
| `boundary_on_line_start` | Every line has the same length and chunk sizes are L, 3L, L±1, so boundaries land exactly on `\n` |
| `one_line_longer_than_chunks` | A 1 MB valid line and a 300 KB garbage line, much longer than 64 KB chunks |
| `blank_and_whitespace_lines` | Blank, tab-only and `\r`-only lines |
| `crlf_line_endings` | Windows `\r\n` endings |
| `no_final_newline` | A generated log without the final `\n` |
| `prime_line_count` | 10,007 lines at a 5% malformed rate: nothing divides evenly |

With 1-byte chunks, *every* byte is a boundary, so every possible position of a cut gets tested.

**The self-test** (`verify.py --self-test`) sets `LOGA_NAIVE_SPLIT=1`, which makes workers cut at raw byte positions. The check must then report a mismatch, and it does. A test that can't fail proves nothing, and this shows ours can.

---

## 10. How the measurements work

- **What is timed:** from the file name to the finished report, for both versions. So both include the same reading I/O. The parallel time also includes starting and stopping the worker processes, because a real user pays for that too.
- **5 repeats, median.** The median ignores one-off spikes, such as an antivirus scan. Min and max are kept in the CSVs to show the spread.
- **Interleaved rounds.** A lesson we learned the hard way: a laptop CPU changes its clock speed all the time (turbo, heat, the charger). In our first benchmark run, the serial time for the same 1M-line log moved from 7.2 s to about 3.5 s within 15 minutes. That run measured serial once at the start, so it produced impossible results like "1 worker is faster than serial" and "E = 1.41". So every experiment now runs in rounds:

```
   round 1:  serial | p=1 | p=2 | p=4 | ... | p=16
   round 2:  serial | p=1 | p=2 | p=4 | ... | p=16
   ...  (5 rounds)                 median per column
```

  Each configuration, including its own serial baseline, gets runs from every part of the session. A clock change then affects all configurations alike, and their medians stay comparable. The discarded first run is kept in `results/run1_discarded/` as evidence.
- **Warm cache.** Every log is read once before measuring, so all runs see the same disk state.
- **Formulas:**
  - speed-up `S = T_serial / T_parallel`
  - efficiency `E = S / p`
  - Karp-Flatt serial fraction `e = (1/S - 1/p) / (1 - 1/p)`, an estimate of Amdahl's serial fraction made from each measurement. If `e` grows with p, the overhead is growing (process start-up, merging, transfer), not just a fixed serial part.
- **The time breakdown** (`breakdown.csv`):

| Part | Measured where |
|---|---|
| setup | Parent: Pool start + task planning + Pool close/join |
| read | Workers: open, seek, read and split. Summed over all tasks, then divided by p (an average per worker) |
| parse | Workers: `add_lines`, the same way |
| transfer | `pickle.dumps` in the worker (÷ p) + `pickle.loads` in the parent |
| merge | Parent: `merge_summaries` |
| report | Parent: `build_report` |
| other | Total minus all of the above: waiting, pipe transfer, idle workers, load imbalance |

**Imbalance** = the busiest worker's busy time ÷ the average worker's busy time. 1.0 is perfect balance.

---

## 11. Results and what they mean

All numbers come from `results/*.csv`, measured on an Intel i5-10310U (4 cores / 8 threads), 15.8 GB RAM, Windows 11, Python 3.11.9 and AC power. Each is the median of 5 interleaved rounds.

### 11.1 Correctness: everything passes

`results/verify_output.txt`: **ALL CHECKS PASSED**.

- 12 awkward inputs gave 260 parallel runs (every worker count, chunks from 1 byte up, all 3 Pool modes, the line-shipping design and threads). All were byte-identical to serial.
- On the 1M-line log, 6 configurations were identical. The line count is 1,000,000, matching the file. The malformed count is 9,729, matching what the generator injected.
- `verify.py --self-test`: the deliberately broken split **is** detected.

### 11.2 Speed-up vs workers

![speed-up](results/speedup_workers.png)

| p | 1 | 2 | 3 | 4 | 5 | 6 | 8 | 12 | 16 |
|---|---|---|---|---|---|---|---|---|---|
| time (s), serial = 5.55 | 5.53 | 3.49 | 3.11 | 2.77 | 2.80 | **2.45** | 2.51 | 2.78 | 3.27 |
| S | 1.00 | 1.59 | 1.78 | 2.01 | 1.98 | **2.27** | 2.21 | 2.00 | 1.70 |
| E | 1.00 | 0.80 | 0.59 | 0.50 | 0.40 | 0.38 | 0.28 | 0.17 | 0.11 |
| Karp-Flatt e | | 0.26 | 0.34 | 0.33 | 0.38 | 0.33 | 0.37 | 0.45 | 0.56 |

How to read it:
- **p=1 is about equal to serial (1.00).** The cost of one extra process (about 0.3 s) is small next to 5.5 s of work.
- **The curve flattens after 4.** There are only 4 physical cores. Workers 5–8 run on hyper-threads, which add only about 10%.
- **Past 8 it falls.** 16 processes fight over 8 logical CPUs. Start-up time (0.33 s) and waiting (1.5 s) grow, while the parse time per worker hardly shrinks.

### 11.3 Where the time goes, and why it stops at about 2×

![breakdown](results/breakdown.png)

![cpu work](results/cpu_work.png)

**The bottleneck explained (p=4):** the ideal time is 5.55 / 4 = 1.39 s and the real time is 2.77 s. The 1.38 s difference breaks down as:

```
  0.80 s   cores slow down under load  <- the biggest part (see cpu_work.png)
  0.37 s   waiting / pipe / slowest-chunk tail ("other")
  0.18 s   truly serial parent work: Pool start+stop, unpickle, merge, report
  0.02 s   reading
  ------
  1.38 s
```

`cpu_work.png` is the key evidence. The same million lines cost **4.96 CPU-seconds** to parse with 1 worker, but **8.50 CPU-seconds** in total with 4 workers (1.71×), and 12.6 with 8 workers (2.53×). Each core really is slower when its neighbours are busy:

- This is a **15 W laptop chip**. With one core busy it turbo-boosts high. With all 4 busy it must share the power and heat budget, so every core runs at a lower clock.
- All cores share the **L3 cache and memory bandwidth**, and our dicts (pages, 5,000 clients) are hit on every line.
- Past p=4, **two hyper-threads share one core's execution units**.

**Amdahl check:** the truly serial part is about 0.18 s of 5.55 s, about 3%, so Amdahl's law alone would allow about 30×. The serial fraction is therefore *not* what stops us. The limit is the per-core slow-down plus overheads that *grow* with p, which is exactly what the rising Karp–Flatt value says.

**Disk:** reading runs at 1,914 MB/s, parsing at 16 MB/s on one core. Parsing is 120 times slower, so the disk is never the limit (`disk.csv`).

### 11.4 Chunk size × workers

![chunks](results/chunks.png)

| chunk | 0.1 MB | 0.5 MB | 2 MB | 8 MB | 31 MB | auto |
|---|---|---|---|---|---|---|
| p=2 time (s) | 3.99 | 3.26 | 3.10 | 3.08 | 2.97 | 2.89 |
| p=4 time (s) | 2.94 | 2.56 | 2.46 | 2.42 | **3.37** | **2.34** |
| p=8 time (s) | 2.95 | 2.48 | 2.41 | **2.30** | **3.64** | 2.42 |
| tasks | 620 | 124 | 31 | 8 | 2 | 4 per worker |

- **Too small (0.1 MB):** 620 tasks, each with a file open, a dispatch and a summary to pickle and merge. Transfer plus merge rises to 0.63–0.68 s.
- **Too big (31 MB = 2 chunks):** with 4 or 8 workers, only 2 do anything. Imbalance is 2.0 and 4.0, the worst times.
- **In between (2 MB to auto):** a flat, good region. Our default of 4 chunks per worker sits in it.

### 11.5 Pool methods and split strategy

![modes and split](results/modes_split.png)

- **`map` vs `imap_unordered` vs `map_async`:** no consistent winner. `imap_unordered` was fastest at p=4 but not at p=8, and all the min–max ranges overlap (2.0–4.0 s). That's expected: the only thing `imap_unordered` can overlap is merging, which takes just 0.04–0.08 s. Conclusion: the choice doesn't matter for this job, so use the simplest, `map`.
- **Byte ranges vs raw lines:** byte ranges win at every p (2.68 vs 3.36 s, 2.53 vs 2.75 s, 2.83 vs 3.41 s). The parent spends 0.26–0.61 s reading and splitting before any worker starts, then pickles all the lines.

### 11.6 Threads vs processes

![threads](results/threads_vs_processes.png)

Threads give 0.99–1.11× at every p, so they're useless here. Processes give 1.54× (p=2) and 1.83× (p=4). This is the GIL: parsing is pure Python, so only one thread runs at a time. Processes each have their own interpreter and their own GIL.

### 11.7 Speed-up vs problem size

![sizes](results/speedup_sizes.png)

| lines | 250K | 500K | 1M | 2M |
|---|---|---|---|---|
| serial (s) | 0.94 | 2.62 | 4.33 | 10.78 |
| S at p=4 | 1.14 | 1.42 | 1.56 | **2.27** |
| S at p=8 | 0.93 | 1.37 | 1.61 | 2.25 |

Bigger inputs give a bigger speed-up, because the fixed costs (start-up, transfer, merge) are paid once and spread over more work. At 250K lines with 8 workers, parallel is *slower* than serial (0.93×): starting 8 processes costs more than they save. **Recommendation:** for small logs (under about 250K lines), run serially.

### 11.8 Final recommendation

Use **6–8 workers** (the default `cpu_count()` = 8 is within 3% of the best) and **4 chunks per worker** (the default). Never use more than 8. Expect about 2.2× on this laptop for 1M lines, and more on larger logs or on a desktop CPU that holds its clock speed under load.

### 11.9 A lesson from the first benchmark run

The first full run measured serial once at the start, and then the laptop's clock speed changed. It produced impossible values: "1 worker is faster than serial" and "E = 1.41". We threw it away (kept in `results/run1_discarded/`) and switched to interleaved rounds (section 10). Worth mentioning in the viva: it shows why the handout insists on repeated runs and medians, and why a benchmark has to be checked for sanity, not just run.

---

## 12. Viva questions with answers

**Why split by byte ranges and not by lines?**
To split by lines you have to read the whole file first, in the parent, serially, just to find the newlines. Then the lines have to be pickled to the workers. Byte ranges need only the file size, and each worker reads its own part. We measured both (`split` experiment): line shipping was slower at every p.

**How do you handle a line that crosses a chunk boundary?**
A line belongs to the chunk where it starts. A worker skips the partial line at its start (that line is the previous chunk's) and finishes the line that crosses its end. Each line has one start byte, so it's processed exactly once. It's tested with 1-byte chunks and a 1 MB line.

**How do you know no line is lost or counted twice?**
Three independent checks: (1) the parallel JSON equals the serial JSON exactly; (2) `lines_total` equals the `\n` count of the file; (3) the malformed count equals what the generator injected. Plus a self-test proving that a broken split is detected.

**What does a worker return, and why?**
A small summary of counts (about 120–150 KB), not the lines. Sending data between processes means pickling and copying it, so less data means less overhead. The summary's size depends on the number of distinct pages and clients, not the number of lines.

**Why is the parallel result exactly equal, not just "close enough"?**
All accumulations are integers (counts, milliseconds, seconds), and integer `+`, `min` and `max` give the same result in any order. The only division is done once at the end on identical totals, and ties are broken by name. So the tolerance is zero. (P1 needs a tolerance because of floating-point reductions. We avoided floats on purpose.)

**What limits your speed-up?**
Measured at p=4 (ideal 1.39 s, real 2.77 s): (1) the biggest part, 0.80 s, is that **each core gets slower when more cores are busy**. Total parse CPU time grows from 4.96 s (p=1) to 8.50 s (p=4), because this 15 W laptop chip lowers its clock under all-core load and the cores share cache and memory (`cpu_work.png`). (2) 0.37 s of waiting, pipe transfer and the slowest-chunk tail. (3) Only 0.18 s of truly serial parent work: Pool start and stop, unpickling, merging and the report. That's about 3%, so Amdahl's law alone would allow about 30x. (4) Past 4 workers there are only hyper-threads. (5) It is not the disk: reading is 120 times faster than parsing.

**Why do threads not help?**
The GIL. Only one thread runs Python bytecode at a time, and parsing is pure-Python CPU work. Threads only help when the work releases the GIL, as with blocking I/O, which was the Lab 5 sockets case.

**Why `chunksize=1` in `pool.map`?**
Our tasks already are chunks of the size we chose. If the Pool batched them again, we'd lose control of load balance.

**Small chunks vs large chunks?**
Large chunks (one per worker) have the least overhead, but a worker that finishes early sits idle, and with fewer chunks than workers some workers do nothing. Tiny chunks balance perfectly, but each task costs a dispatch, a file open and seek, and a summary to pickle and merge, about 120–150 KB per task. Measured: 0.1 MB chunks cost 0.63 s in transfer and merging. 31 MB chunks (2 tasks) leave workers idle (imbalance 2.0 at p=4, 4.0 at p=8). Anything from 2 MB to our default of 4 chunks per worker is in the flat, good region.

**`map` vs `imap_unordered` vs `map_async`?**
`imap_unordered` merges results as they arrive, overlapping the merge with parsing. That's safe only because our merge is order-independent. `map` and `map_async` wait for everything first. Measured: no consistent winner, and all ranges overlap, because the merge that `imap_unordered` can overlap takes only 0.04–0.08 s. So we use `map`, the simplest.

**Which requirement did you give up?**
Memory-bounded streaming in the serial version: it reads the whole file into memory, about 0.06 GB per million lines. That's the "memory vs speed" trade-off. The parallel workers do stream: each holds only its own chunk. We also don't keep per-request order. First and last time per client use min/max, which give the right answer without needing order.

**What does the `if __name__ == "__main__":` guard do?**
On Windows, workers are started with spawn. Each one re-imports the main module, and without the guard each worker would start its own Pool, again and again.

**How would you recommend running it?**
6–8 workers. The default `cpu_count()` = 8 is within 3% of the best (p=6, 2.27x) and about 10% better than p=4, thanks to hyper-threading. Use the default of 4 chunks per worker, never more than 8 workers, and serial for logs under about 250K lines, where 8 workers are slower than serial.

---

## 13. The 5-minute demo

Generate the log before the demo. It takes 20 s and doesn't need to be shown.

```
python serial.py   data/access_1M.log                   (about 4-6 s; shows the report)
python parallel.py data/access_1M.log --workers 4       (about 2-3 s; shows the time breakdown)
python verify.py   --skip-main                          (12 awkward inputs: ALL CHECKS PASSED)
python verify.py   --self-test                          (the broken split is caught)
open results/speedup_workers.png and results/breakdown.png
```

What to say:
1. The problem and the four demands (section 1).
2. The split: byte ranges plus the boundary rule (section 5).
3. The proof: an exact match on awkward inputs, and the self-test.
4. The numbers: the speed-up curve, where it flattens, and why (the breakdown).

---

## 14. Glossary

| Term | Meaning |
|---|---|
| Chunk | A byte range `[start, end)` of the log file, given to one task |
| Task | One unit of work sent to the Pool: `(path, start, end)` |
| Summary | The small per-chunk result: counts per page, client, hour and status |
| Merge | Adding summaries together (`+`, `min`, `max`) |
| Spawn | How Windows starts worker processes: a fresh interpreter that re-imports the module |
| GIL | Global Interpreter Lock: one thread at a time runs Python bytecode in a process |
| Pickle | Python's serialisation. Everything sent between processes is pickled. |
| Speed-up S | `T_serial / T_parallel` |
| Efficiency E | `S / p`: how much of each worker is useful |
| Amdahl's law | `S(p) = 1 / (f + (1-f)/p)`. The serial fraction f caps S at `1/f` |
| Karp-Flatt e | The serial fraction measured from S: `(1/S - 1/p)/(1 - 1/p)` |
| Load imbalance | The busiest worker's time ÷ the average worker's time |
| Hyper-threading | 2 logical CPUs per physical core. They share the core's execution units, so they don't double CPU-bound speed. |
