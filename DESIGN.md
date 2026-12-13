# Design note: Access-Log Analytics with multiprocessing

CSC-334 PDC Lab, BCS-8B, Project 3.
**Hardware:** Intel i5-10310U (4 cores / 8 threads, 15 W laptop chip), 15.8 GB RAM, Windows 11, Python 3.11.9, AC power, warm file cache.
**Method:** each value is the median of 5 interleaved rounds (see `GUIDE.md` Â§10).

## 1. Chosen design

This is a **split, map, merge over byte ranges**.

- **Split.** The parent reads only the file size and cuts the file into byte ranges, 4 per worker by default.
- **Map.** Each worker opens the file itself and applies the boundary rule: *a line belongs to the chunk in which it starts*. It skips the partial first line and finishes the last one. It then parses its lines with the shared `parse_line` and returns a small integer summary of about 130 KB (counts and millisecond sums per page, client, hour and status).
- **Merge.** The parent adds the summaries together with `+`, `min` and `max`, then calls the same `build_report` as the serial version.

All accumulation is on integers, so the merge is order-independent and the parallel report is **byte-identical** to the serial one, with a tolerance of zero.

**Malformed lines.** A line is malformed if it breaks any of 7 rules in `common.parse_line`. Such lines are counted and skipped, and parsing works on bytes, so even random garbage can't raise an exception.

## 2. Alternatives rejected (with evidence)

| Alternative | Why rejected | Measured |
|---|---|---|
| Parent reads the file and sends raw lines to the workers | Reading and splitting become serial in the parent, and 62 MB is pickled through pipes | Slower at every p: 3.36 vs 2.68 s (p=2), 2.75 vs 2.53 s (p=4), 3.41 vs 2.83 s (p=8) |
| Threads instead of processes | The GIL lets only one thread at a time run the pure-Python parser | Speed-up 0.99â€“1.11Ã— at p=1â€“8, against 1.54â€“1.83Ã— for processes |
| Very small chunks (0.1 MB) | 620 tasks, each with a file open and a summary to pickle and merge | Transfer + merge cost 0.63 s, against 0.09 s with the default chunks (p=4) |
| Fewer chunks than workers (31 MB) | Workers sit idle | Imbalance 2.0 (p=4) and 4.0 (p=8); slowest of all chunk sizes for those p |
| Returning parsed records instead of a summary | About a million objects to pickle, instead of a fixed-size summary | Not built: the line-shipping test already shows pickling bulk data costs more than it saves |

## 3. The bottleneck found

| Measurement | Result |
|---|---|
| Profile (serial) | Parsing is **95%** of the time (5.29 of 5.55 s). Reading the file is 0.26 s, and the disk delivers 1,914 MB/s against a parsing speed of 16 MB/s. **The CPU, not the disk, is the bottleneck**, so parsing is the stage worth parallelising. |
| Speed-up (1M lines) | p=2: 1.59Ã—, p=4: **2.01Ã—**, p=6: 2.27Ã— (best), p=8: 2.21Ã—, p=16: 1.70Ã— |
| Why it is not faster | At p=4 the ideal time is 5.55/4 = 1.39 s and the measured time is 2.77 s. The 1.38 s lost breaks down as shown below. |

The 1.38 s lost at p=4:

1. **0.80 s: each core gets slower when more cores are busy.** Total parse CPU time grows from 4.96 s (p=1) to 8.50 s (p=4), 1.71Ã— more work for the same lines (`cpu_work.png`). A 15 W chip can't hold its single-core turbo clock on all cores, and the cores share the L3 cache and memory bandwidth. Past 4 workers, hyper-threads share a physical core, and the inflation reaches 2.5Ã— at p=8.
2. **0.37 s:** waiting, pipe transfer and the slowest-chunk tail (the "other" part of the breakdown).
3. **0.18 s:** truly serial parent work: Pool start and stop, unpickling, merging and the report. That's 3% of the serial time, so Amdahl's law alone would allow about 30Ã—. **The fixed serial fraction is not the limit.** The Karpâ€“Flatt value (0.33 for p=3â€“8, rising to 0.56 at p=16) is high because the overhead grows with p, not because of serial code.

**Problem size:** at p=4 the speed-up rises from 1.14Ã— (250K lines) to 1.56Ã— (1M) to 2.27Ã— (2M). The fixed costs (process start-up and transfer) are paid once and spread over more work.

## 4. Trade-offs accepted

| Trade-off | Decision |
|---|---|
| Small vs large chunks | 4 chunks per worker (2â€“8 MB here). Load imbalance stays at 1.02â€“1.05, and transfer plus merge stays at or below 0.15 s. |
| Memory vs speed | The serial baseline reads the whole file (about 62 MB per million lines), which is simplest and fastest. Parallel workers hold only their own chunk, so memory per process is bounded. |
| Order vs throughput | We don't keep request order. First and last time per client use `min`/`max`, which are order-independent, so `imap_unordered` is safe. In our runs, `map`, `imap_unordered` and `map_async` were within run-to-run noise (all ranges overlap between 2.0 and 4.0 s), because the merge it could overlap takes only 0.04â€“0.08 s. We use `map`, the simplest. |
| Parallel work vs disk | The disk is 120Ã— faster than parsing, so extra processes are never disk-bound on this machine. |
| Robustness vs speed | The 7 validity checks cost parse time, but a damaged line can never crash the report or be miscounted. |

## 5. Recommendation

Use **6â€“8 workers**. The default, `cpu_count()` = 8, is within 3% of the best (p=6), and both beat p=4 by about 10% thanks to hyper-threading. Use **the default chunking of 4 chunks per worker**. Don't go above 8 workers: at p=16 the start-up and waiting costs make it slower than p=4.

**Correctness evidence** (`results/verify_output.txt`): 12 awkward inputs, from an empty file to a 1 MB line, with chunks down to 1 byte, give 260 identical parallel runs. On the 1M-line log, 6 configurations are identical, the line count matches the file, and the malformed count equals the 9,729 the generator injected. A self-test proves a broken boundary rule is detected.
