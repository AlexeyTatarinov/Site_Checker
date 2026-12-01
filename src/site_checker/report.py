"""Экспорт результатов в CSV (открывается в Excel) и печать таблицы в консоль."""

from __future__ import annotations

import csv
import io

COLUMNS = [
    ("ts", "Время (UTC)"), ("site_id", "Сайт"), ("mirror_role", "Тип зеркала"), ("mirror", "Зеркало"),
    ("page", "Страница"), ("url", "URL"), ("proxy_id", "Прокси"), ("proxy_country", "Страна"),
    ("proxy_city", "Город"), ("exit_ip", "Выходной IP"), ("geo_ok", "Гео совпало"),
    ("http_status", "HTTP"), ("status", "Итог"), ("reasons", "Причины"), ("screenshot", "Скриншот"),
]


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    buf.write("﻿")  # BOM, чтобы Excel правильно открыл кириллицу
    w = csv.writer(buf, delimiter=";")
    w.writerow([title for _, title in COLUMNS])
    for r in rows:
        vals = []
        for key, _ in COLUMNS:
            v = r.get(key)
            if key == "mirror_role":
                v = "основное" if v == "main" else "запасное"
            elif key == "geo_ok":
                v = {1: "да", 0: "НЕТ"}.get(v, "-")
            vals.append("" if v is None else v)
        w.writerow(vals)
    return buf.getvalue()


def print_table(rows: list[dict]) -> None:
    data = [(r["site_id"], r["proxy_id"], r["url"], str(r.get("http_status") or "-"), r["status"], (r.get("reasons") or "")[:70]) for r in rows]
    head = ("Сайт", "Прокси", "URL", "HTTP", "Итог", "Причины")
    widths = [min(max(len(x[i]) for x in data + [head]), 50) for i in range(len(head))]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*head))
    for row in data:
        print(fmt.format(*(c[:w] for c, w in zip(row, widths))))
