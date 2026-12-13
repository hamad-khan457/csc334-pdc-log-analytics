"""
common.py - code shared by EVERY version of the log analyser.

Why one shared file?
    The serial and the parallel versions must produce the *same* report.
    If each version had its own parser or its own report code they could
    drift apart, and then "parallel == serial" would mean nothing.  So all
    the code that defines the correct answer lives here, and nothing else
    re-implements it:

        split_lines()      the ONE way bytes are cut into lines
        parse_line()       the definition of a valid line (everything else is malformed)
        new_summary()      the small partial result that one worker builds
        add_lines()        fold many lines into a summary
        merge_summaries()  add one partial summary into another
        build_report()     turn the final summary into the morning report
        report_to_json()   the exact text that verify.py compares byte for byte

Log line format (one HTTP request per line):

    10.0.3.17 [13/Dec/2026:08:15:42] "GET /courses/cs334" 200 184
    ^client   ^timestamp             ^method ^page        ^status ^response time (ms)

Why the answer is EXACT (not "close enough"):
    every value we add up is an integer (counts, milliseconds, seconds of the
    day), and integer addition gives the same result in any order.  min/max are
    also order-independent.  So it does not matter which worker handles which
    chunk, or in which order the parent merges the results.  The only division
    (average response time) happens once, at the very end, on identical totals.
"""

import json

TOP_N = 10                      # rows in every "top ..." table of the report
MIN_REQUESTS_FOR_SLOWEST = 20   # a page needs this many hits to count as "slowest"


# ----------------------------------------------------------------------------
# 1. Cutting bytes into lines
# ----------------------------------------------------------------------------
def split_lines(data):
    """Cut a block of bytes into lines, splitting ONLY on b"\\n".

    Used by the serial version on the whole file and by every worker on its
    chunk.  Because each chunk ends exactly at a line end, splitting chunk by
    chunk gives exactly the same lines as splitting the whole file once.

        b""          -> []             (empty file: zero lines)
        b"a\\nb\\n"    -> [b"a", b"b"]
        b"a\\nb"      -> [b"a", b"b"]   (last line without a newline still counts)
        b"\\n"        -> [b""]          (one empty line - it will be malformed)
    """
    lines = data.split(b"\n")
    if lines and lines[-1] == b"":
        lines.pop()            # the "line" after the final newline does not exist
    return lines


# ----------------------------------------------------------------------------
# 2. Parsing one line  (this IS our definition of "malformed")
# ----------------------------------------------------------------------------
def parse_line(line):
    """Return (client, second_of_day, page, status, response_ms), or None.

    A line is VALID only if every rule below holds.  A line that breaks any
    rule is MALFORMED: it is counted and skipped, never allowed to crash us.

      1. it splits on whitespace into exactly 6 fields
      2. client      : four dot-separated numbers, e.g. 10.0.3.17
      3. timestamp   : [DD/Mon/YYYY:HH:MM:SS] exactly 22 chars, HH<24, MM<60, SS<60
      4. method      : a double quote followed by capital letters, e.g. "GET
      5. page        : starts with / and ends with a double quote
      6. status      : exactly 3 digits, between 100 and 599
      7. response_ms : digits only (whole milliseconds, never negative)

    Works on bytes, not str: no decoding cost, and random garbage bytes
    (invalid UTF-8, \\x00, stray \\r) cannot raise an exception.
    A trailing \\r (Windows line ending) is whitespace, so split() removes it.
    """
    fields = line.split()
    if len(fields) != 6:
        return None
    client, stamp, method, page, status, ms = fields

    octets = client.split(b".")
    if (len(octets) != 4 or not octets[0].isdigit() or not octets[1].isdigit()
            or not octets[2].isdigit() or not octets[3].isdigit()):
        return None

    if len(stamp) != 22 or stamp[:1] != b"[" or stamp[-1:] != b"]":
        return None
    hh, mm, ss = stamp[13:15], stamp[16:18], stamp[19:21]
    if not (hh.isdigit() and mm.isdigit() and ss.isdigit()):
        return None
    hour, minute, second = int(hh), int(mm), int(ss)
    if hour > 23 or minute > 59 or second > 59:
        return None

    if method[:1] != b'"' or not method[1:].isalpha() or not method[1:].isupper():
        return None
    if page[:1] != b"/" or page[-1:] != b'"':
        return None

    if len(status) != 3 or not status.isdigit():
        return None
    code = int(status)
    if code < 100 or code > 599:
        return None
    if not ms.isdigit():
        return None

    return client, hour * 3600 + minute * 60 + second, page[:-1], code, int(ms)


# ----------------------------------------------------------------------------
# 3. The partial result ("summary") - small, so it is cheap to send between processes
# ----------------------------------------------------------------------------
def new_summary():
    """An empty summary.  Only plain dicts, lists and ints, so pickling is fast."""
    return {
        "lines": 0,                 # every line seen (valid + malformed)
        "valid": 0,
        "malformed": 0,
        "pages": {},                # page   -> [requests, total_response_ms]
        "clients": {},              # client -> [requests, first_second, last_second]
        "status": {},               # status code -> requests
        "hour_requests": [0] * 24,  # requests per hour of the day
        "hour_errors": [0] * 24,    # requests with status >= 400 per hour
    }


def add_lines(summary, lines):
    """Parse every line and fold it into `summary` (the hot loop of the program)."""
    pages = summary["pages"]
    clients = summary["clients"]
    status_counts = summary["status"]
    hour_requests = summary["hour_requests"]
    hour_errors = summary["hour_errors"]
    valid = malformed = 0

    for line in lines:
        record = parse_line(line)
        if record is None:
            malformed += 1
            continue
        valid += 1
        client, sec, page, code, ms = record

        p = pages.get(page)
        if p is None:
            pages[page] = [1, ms]
        else:
            p[0] += 1
            p[1] += ms

        c = clients.get(client)
        if c is None:
            clients[client] = [1, sec, sec]
        else:
            c[0] += 1
            if sec < c[1]:
                c[1] = sec          # earliest request (order-independent: min)
            if sec > c[2]:
                c[2] = sec          # latest request   (order-independent: max)

        status_counts[code] = status_counts.get(code, 0) + 1
        hour = sec // 3600
        hour_requests[hour] += 1
        if code >= 400:
            hour_errors[hour] += 1

    summary["valid"] += valid
    summary["malformed"] += malformed
    summary["lines"] += valid + malformed
    return summary


def merge_summaries(total, part):
    """Add the partial summary `part` into `total` (in place) and return `total`.

    Every operation is +, min or max on integers, so the final result is the
    same whatever order the parts arrive in (this is why imap_unordered is safe).
    """
    total["lines"] += part["lines"]
    total["valid"] += part["valid"]
    total["malformed"] += part["malformed"]

    pages = total["pages"]
    for page, (n, ms) in part["pages"].items():
        p = pages.get(page)
        if p is None:
            pages[page] = [n, ms]
        else:
            p[0] += n
            p[1] += ms

    clients = total["clients"]
    for client, (n, first, last) in part["clients"].items():
        c = clients.get(client)
        if c is None:
            clients[client] = [n, first, last]
        else:
            c[0] += n
            if first < c[1]:
                c[1] = first
            if last > c[2]:
                c[2] = last

    status_counts = total["status"]
    for code, n in part["status"].items():
        status_counts[code] = status_counts.get(code, 0) + n

    for h in range(24):
        total["hour_requests"][h] += part["hour_requests"][h]
        total["hour_errors"][h] += part["hour_errors"][h]
    return total


# ----------------------------------------------------------------------------
# 4. The report
# ----------------------------------------------------------------------------
def _text(raw):
    """bytes -> str for the report.  backslashreplace never fails and is deterministic."""
    return raw.decode("ascii", "backslashreplace")


def _hms(sec):
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def build_report(summary, top_n=TOP_N):
    """Turn a (merged) summary into the morning report, as a plain dict.

    Every ranking is sorted by (value, then name), so ties are always broken
    the same way and the report is fully deterministic.
    """
    pages = summary["pages"]
    clients = summary["clients"]
    total = summary["lines"]

    top_pages = sorted(pages.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_n]
    busiest = sorted(clients.items(), key=lambda kv: (-kv[1][0], kv[0]))[:top_n]
    eligible = [(p, v) for p, v in pages.items() if v[0] >= MIN_REQUESTS_FOR_SLOWEST]
    slowest = sorted(eligible, key=lambda kv: (-(kv[1][1] / kv[1][0]), kv[0]))[:top_n]

    per_hour = []
    for h in range(24):
        req, err = summary["hour_requests"][h], summary["hour_errors"][h]
        per_hour.append({
            "hour": f"{h:02d}",
            "requests": req,
            "errors": err,
            "error_rate_percent": round(100 * err / req, 3) if req else 0.0,
        })

    return {
        "lines_total": total,
        "lines_valid": summary["valid"],
        "lines_malformed": summary["malformed"],
        "malformed_percent": round(100 * summary["malformed"] / total, 3) if total else 0.0,
        "distinct_pages": len(pages),
        "distinct_clients": len(clients),
        "top_pages": [{"page": _text(p), "requests": v[0]} for p, v in top_pages],
        "error_rate_per_hour": per_hour,
        "busiest_clients": [
            {"client": _text(c), "requests": v[0], "first_seen": _hms(v[1]), "last_seen": _hms(v[2])}
            for c, v in busiest
        ],
        "slowest_endpoints": [
            {"page": _text(p), "requests": v[0], "avg_ms": round(v[1] / v[0], 2)}
            for p, v in slowest
        ],
        "status_codes": {str(code): n for code, n in sorted(summary["status"].items())},
    }


def report_to_json(report):
    """The canonical text of a report.  verify.py compares these strings exactly."""
    return json.dumps(report, indent=2) + "\n"


def save_report(report, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(report_to_json(report))


def format_report(report):
    """A short human-readable version of the report for the terminal / demo."""
    out = [
        "=" * 64,
        "  MORNING ACCESS-LOG REPORT",
        "=" * 64,
        f"  lines: {report['lines_total']:,}   valid: {report['lines_valid']:,}   "
        f"malformed: {report['lines_malformed']:,} ({report['malformed_percent']}%)",
        f"  distinct pages: {report['distinct_pages']}   distinct clients: {report['distinct_clients']}",
        "",
        "  Most requested pages:",
    ]
    for row in report["top_pages"][:5]:
        out.append(f"    {row['requests']:>9,}  {row['page']}")
    out.append("  Busiest clients:")
    for row in report["busiest_clients"][:5]:
        out.append(f"    {row['requests']:>9,}  {row['client']:<16} {row['first_seen']} -> {row['last_seen']}")
    out.append("  Slowest endpoints (avg ms):")
    for row in report["slowest_endpoints"][:5]:
        out.append(f"    {row['avg_ms']:>9.2f}  {row['page']}  ({row['requests']} req)")
    worst = max(report["error_rate_per_hour"], key=lambda r: r["error_rate_percent"])
    out.append(f"  Worst hour for errors: {worst['hour']}:00  ({worst['error_rate_percent']}% of "
               f"{worst['requests']:,} requests)")
    out.append("=" * 64)
    return "\n".join(out)
