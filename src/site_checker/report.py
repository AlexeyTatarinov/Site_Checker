"""Отчёты: JSONL со всеми деталями и CSV для Excel."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .models import CheckResult

CSV_COLUMNS = [
    "Timestamp", "Website", "URL", "Proxy", "Proxy Country", "Proxy City", "Exit IP",
    "Geo Country", "Geo City", "Geo Check", "HTTP Status", "Response Time ms", "Final URL",
    "Browser Loaded", "Title", "Content Check", "Key Elements", "Network Errors",
    "JS Errors", "Screenshot", "Final Status", "Reasons",
]


def _row(r: CheckResult) -> dict:
    b = r.browser
    content_ok = b.loaded and not b.missing_text and b.title_ok is not False and not b.block_hits
    return {
        "Timestamp": r.timestamp,
        "Website": r.site_id,
        "URL": r.url,
        "Proxy": r.proxy_id,
        "Proxy Country": r.proxy_country,
        "Proxy City": r.proxy_city,
        "Exit IP": r.geo.exit_ip or "",
        "Geo Country": r.geo.country or "",
        "Geo City": r.geo.city or "",
        "Geo Check": {True: "OK", False: "MISMATCH", None: "-"}[r.geo.matches_expected],
        "HTTP Status": r.http.status_code or r.http.error or "",
        "Response Time ms": r.http.response_time_ms or "",
        "Final URL": b.final_url or r.http.final_url or "",
        "Browser Loaded": "yes" if b.loaded else "no",
        "Title": b.title or "",
        "Content Check": "OK" if content_ok else ("-" if not b.loaded else "FAIL"),
        "Key Elements": "OK" if b.loaded and not b.missing_selectors else ("; ".join(b.missing_selectors) or "-"),
        "Network Errors": len(b.failed_requests),
        "JS Errors": len(b.js_errors),
        "Screenshot": b.screenshot or "",
        "Final Status": r.status.value,
        "Reasons": "; ".join(r.reasons),
    }


def write_reports(results: list[CheckResult], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl = out_dir / "results.jsonl"
    csv_path = out_dir / "results.csv"
    with jsonl.open("w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r.to_dict(), ensure_ascii=False) + "\n")
    # utf-8-sig, чтобы Excel правильно открыл кириллицу
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS, delimiter=";")
        w.writeheader()
        for r in results:
            w.writerow(_row(r))
    return jsonl, csv_path


def print_table(results: list[CheckResult]) -> None:
    rows = [(r.site_id, r.proxy_id, r.url, str(r.http.status_code or "-"), r.status.value, "; ".join(r.reasons)[:80]) for r in results]
    head = ("Site", "Proxy", "URL", "HTTP", "Status", "Reasons")
    widths = [max(len(x[i]) for x in rows + [head]) for i in range(len(head))]
    widths[2] = min(widths[2], 50)
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*head))
    for row in rows:
        print(fmt.format(*(c[:w] for c, w in zip(row, widths))))
