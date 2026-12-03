"""Командная строка.

    site-checker validate            проверить конфиг
    site-checker run                 один прогон сейчас, результат в базу и в консоль
    site-checker serve               дашборд + проверки по расписанию
"""

from __future__ import annotations

import argparse
import logging
import os

from .config import load_config
from .report import print_table
from .storage import Storage


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="site-checker", description="Проверка доступности зеркал через гео-прокси")
    ap.add_argument("--config", default=os.environ.get("SITE_CHECKER_CONFIG", "config.yaml"))
    ap.add_argument("--data", default=os.environ.get("SITE_CHECKER_DATA", "data"), help="папка для базы и скриншотов")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("validate", help="проверить конфиг")
    run = sub.add_parser("run", help="один прогон сейчас")
    run.add_argument("--site", help="только этот сайт")
    run.add_argument("--proxy", help="только этот прокси")
    srv = sub.add_parser("serve", help="дашборд и расписание")
    srv.add_argument("--host", default=os.environ.get("SITE_CHECKER_HOST", "127.0.0.1"))
    srv.add_argument("--port", type=int, default=int(os.environ.get("SITE_CHECKER_PORT", "8000")))
    srv.add_argument("--no-schedule", action="store_true", help="не запускать проверки по расписанию")
    dm = sub.add_parser("demo", help="дашборд на выдуманных данных (без прокси)")
    dm.add_argument("--dir", default="demo", help="куда положить демо-данные")
    dm.add_argument("--port", type=int, default=8000)
    sub.add_parser("quick", help="одна быстрая проверка (только HTML) всех пар")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.cmd in ("serve", "run", "quick"):
        from .logfile import setup_file_log

        logging.info("BraveRave: команда %s, конфиг %s, журнал %s", args.cmd, args.config, setup_file_log(args.data))

    if args.cmd == "demo":
        import uvicorn

        from .demo import create_demo
        from .web import create_app

        cfg_path = create_demo(args.dir)
        print(f"Демо-данные: {cfg_path.parent}. Дашборд: http://127.0.0.1:{args.port}")
        uvicorn.run(create_app(cfg_path, cfg_path.parent / "data", enable_scheduler=False),
                    host="127.0.0.1", port=args.port, log_level="warning")
        return 0

    cfg = load_config(args.config)

    if args.cmd == "quick":
        from .runner import run_quick

        storage = Storage(args.data)
        run_id, bad = run_quick(cfg, storage)
        print_table(storage.run_results(run_id))
        return 0

    if args.cmd == "validate":
        jobs = cfg.jobs()
        mirrors = sum(len(s.mirror_list()) for s in cfg.sites)
        print(f"OK: сайтов {len(cfg.sites)}, зеркал {mirrors}, прокси {len(cfg.proxies)}, проверок за прогон {len(jobs)}")
        if cfg.schedule.times:
            print(f"Расписание: {', '.join(cfg.schedule.times)} ({cfg.schedule.timezone})")
        else:
            print("Расписание: полные проверки только по кнопке «Проверить сейчас»")
        for p in cfg.proxies:
            print(f"  прокси {p.id}: {p.label()} {'(без прокси)' if p.is_direct else p.server}{' с логином' if p.username else ''}")
        return 0

    if args.cmd == "run":
        from .runner import run_all

        storage = Storage(args.data)
        run_id, _ = run_all(cfg, storage, "cli", args.site, args.proxy)
        print()
        print_table(storage.run_results(run_id))
        print(f"\nПрогон #{run_id} сохранён в {storage.db_path}")
        return 0

    if args.cmd == "serve":
        import uvicorn

        from .web import create_app

        if args.host not in ("127.0.0.1", "localhost") and not os.environ.get("DASHBOARD_PASSWORD"):
            logging.warning("Дашборд открыт наружу без пароля! Задайте DASHBOARD_PASSWORD в .env")
        app = create_app(args.config, args.data, enable_scheduler=not args.no_schedule)
        print(f"Дашборд: http://{args.host}:{args.port}")
        uvicorn.run(app, host=args.host, port=args.port, log_level="info")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
