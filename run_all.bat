@echo off
REM run_all.bat - the whole project, start to finish (Windows).  About 35-40 minutes.
REM Run from inside the log_analytics folder.
cd /d "%~dp0"

echo === 1. generate the 1M-line log (seed 42) ===
python gen_log.py --lines 1000000 --seed 42 --out data/access_1M.log || goto :error

echo === 2. serial baseline ===
python serial.py data/access_1M.log --out reports/report_serial.json || goto :error

echo === 3. parallel version (4 workers) ===
python parallel.py data/access_1M.log --workers 4 --out reports/report_parallel.json --quiet || goto :error

echo === 4. correctness: parallel == serial on the main log and all awkward inputs ===
python verify.py || goto :error
python verify.py --self-test || goto :error

echo === 5. benchmarks (5 repeats, median) ===
python bench.py --repeats 5 || goto :error

echo === 6. charts ===
python plot.py || goto :error

echo.
echo DONE - reports in reports\, tables and charts in results\
exit /b 0

:error
echo FAILED with exit code %errorlevel%
exit /b %errorlevel%
