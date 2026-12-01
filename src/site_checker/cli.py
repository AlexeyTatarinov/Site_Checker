"""Командная строка: site-checker run --config config.yaml"""

from __future__ import annotations

import argparse
from pathlib import Path

from .config import load_config
from .report import print_table, write_reports
from .runner import run_all


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="site-checker", description="Проверка доступности сайтов через прокси")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="прогнать все назначения из конфига")
    run.add_argument("--config", default="config.yaml")
    run.add_argument("--out", default="results")
    run.add_argument("--site", help="только этот сайт")
    run.add_argument("--proxy", help="только этот прокси")
    sub.add_parser("validate", help="проверить конфиг").add_argument("--config", default="config.yaml")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.cmd == "validate":
        n = sum(len(cfg.site(a.site).all_url_checks()) * len(a.proxies) for a in cfg.assignments)
        print(f"OK: {len(cfg.sites)} сайтов, {len(cfg.proxies)} прокси, {n} проверок за прогон")
        return 0

    results, run_dir = run_all(cfg, Path(args.out), args.site, args.proxy)
    jsonl, csv_path = write_reports(results, run_dir)
    print()
    print_table(results)
    print(f"\nОтчёт: {csv_path}\nДетали: {jsonl}\nСкриншоты: {run_dir / 'screenshots'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
