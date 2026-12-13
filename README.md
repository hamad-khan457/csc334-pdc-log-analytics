# Access-Log Analytics at Scale with multiprocessing

CSC-334 Parallel and Distributed Computing (Lab), BCS-8B, Project 3.

The project analyses a web-server access log of a million or more lines. It produces a morning report: the most requested pages, the error rate per hour, the busiest clients and the slowest endpoints. It has a serial baseline and a parallel version built with `multiprocessing`. A verification script proves the parallel report is **byte-for-byte identical** to the serial one.

- How every part works, with diagrams: [GUIDE.md](GUIDE.md)
- The one-page design note: [DESIGN.md](DESIGN.md)

## Requirements

- Python 3.10 or later. The analyser uses only the standard library.
- `matplotlib` for the charts: `pip install --user matplotlib` (or `pip install -r requirements.txt`).
- Tested on Windows 11 with Python 3.11.9. It also runs unchanged on Linux or WSL2.

## Everything in one command

All commands are run from this folder (`log_analytics/`).

```
run_all.bat          (Windows)
bash run_all.sh      (Linux / WSL2)
```

This takes about 35–40 minutes, most of it for the benchmarks.

## Step by step

| Step | Command | Output |
|---|---|---|
| 1. Make the 1M-line log (about 62 MB, 20 s) | `python gen_log.py --lines 1000000 --seed 42 --out data/access_1M.log` | `data/access_1M.log`, `data/access_1M.log.meta.json` |
| 2. Serial baseline | `python serial.py data/access_1M.log` | `reports/report_serial.json` |
| 3. Parallel version | `python parallel.py data/access_1M.log --workers 4` | `reports/report_parallel.json` and a time breakdown |
| 4. Threaded version (for the GIL comparison) | `python threaded.py data/access_1M.log --workers 4` | `reports/report_threaded.json` |
| 5. Prove parallel equals serial | `python verify.py` | `results/verify_output.txt`. Exit code 0 means every check passed. |
| 6. Prove the verifier catches a bug | `python verify.py --self-test` | Breaks the chunk-boundary rule on purpose and confirms the check fails |
| 7. Benchmarks (5 repeats, median) | `python bench.py` (or `--only workers,split`) | `results/*.csv`, `results/bench_log.txt`, `results/hardware.json` |
| 8. Charts | `python plot.py` | `results/*.png` |

### Useful options

```
python gen_log.py  --lines N --seed S --bad-rate 0.01 [--crlf] [--no-final-newline] --out FILE
python parallel.py LOG --workers P [--chunk-mb 2] [--mode map|imap_unordered|map_async] [--split bytes|lines]
python bench.py    --repeats 5 --only workers,chunks,modes,threads,split,sizes,disk
python verify.py   [--skip-main] [--self-test]
```

`--split lines` runs the rejected design, where the parent reads the file and sends the raw lines to the workers. It's kept so the design note's choice can be backed by measurements.

## Files

| File | Role | Owner |
|---|---|---|
| `common.py` | The shared definition of a correct answer: line splitting, the parser and its malformed-line rules, partial summaries, merging, and the report | A + B |
| `gen_log.py` | Seeded generator for a realistic log, with 8 kinds of malformed lines | A |
| `serial.py` | Serial baseline | A |
| `parallel.py` | Byte-range chunking, the worker function, the 3 Pool modes, merging and the time breakdown | B |
| `threaded.py` | The same job with `ThreadPoolExecutor` | B |
| `verify.py` | Exact-equality checks on the main log and 12 awkward inputs, plus a self-test | A |
| `bench.py` | All experiments: 5 repeats each, median, S and E | B |
| `plot.py` | Charts | A |
| `DESIGN.md`, `GUIDE.md`, `CONTRIBUTIONS.md` | Design note, study guide, contribution log | A + B |

## Reproducing the data

The logs aren't committed (`data/` is in `.gitignore`). The same command and seed always recreate a byte-identical file:
`python gen_log.py --lines 1000000 --seed 42 --out data/access_1M.log`.
The benchmark also uses 250K, 500K and 2M-line logs (seed 42), which `bench.py` generates if they're missing.

## Hardware used for the results

Intel Core i5-10310U (4 cores / 8 threads, 1.7 GHz base), 15.8 GB RAM, Windows 11, Python 3.11.9, on AC power. All runs used the same machine, with the disk cache warm. See `results/hardware.json`.
