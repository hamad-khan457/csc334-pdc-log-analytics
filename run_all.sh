#!/usr/bin/env bash
# run_all.sh - the whole project, start to finish (Linux / WSL2 / Git Bash).  About 35-40 minutes.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PYTHON:-python3}

echo "=== 1. generate the 1M-line log (seed 42) ==="
$PY gen_log.py --lines 1000000 --seed 42 --out data/access_1M.log
echo "=== 2. serial baseline ==="
$PY serial.py data/access_1M.log --out reports/report_serial.json
echo "=== 3. parallel version (4 workers) ==="
$PY parallel.py data/access_1M.log --workers 4 --out reports/report_parallel.json --quiet
echo "=== 4. correctness ==="
$PY verify.py
$PY verify.py --self-test
echo "=== 5. benchmarks (5 repeats, median) ==="
$PY bench.py --repeats 5
echo "=== 6. charts ==="
$PY plot.py
echo "DONE - reports in reports/, tables and charts in results/"
