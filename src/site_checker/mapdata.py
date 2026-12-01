"""Данные для карты: точка на каждый прокси, цвет по худшему результату через этот прокси."""

from __future__ import annotations

from .classify import is_proxy_issue
from .config import Config
from .geo import country_info, locate
from .storage import Storage

STATUS_RU = {
    "Accessible": "Доступен",
    "Partially Accessible": "Частично",
    "Inaccessible": "Недоступен",
    "Captcha / Anti-bot": "Капча",
    "Inconclusive": "Не ясно",
}
# Чем больше, тем хуже. Цвет страны = худшая точка в ней.
SEVERITY = {"ok": 0, "nodata": 1, "proxy": 2, "warn": 3, "bad": 4}


def build_map(cfg: Config, storage: Storage, fmt_time) -> dict:
    eff = storage.effective_latest()
    browser = {(r["site_id"], r["mirror"], r["page"], r["proxy_id"]): r
               for r in storage.latest_results(("full", "alarm"))}
    jobs_by_proxy: dict[str, list] = {}
    for j in cfg.jobs():
        jobs_by_proxy.setdefault(j.proxy.id, []).append(j)

    dots = []
    summary = {"pairs": 0, "ok": 0, "problems": 0, "proxy": 0, "nodata": 0}
    last_ts = None
    for p in cfg.proxies:
        jobs = jobs_by_proxy.get(p.id, [])
        if not jobs:
            continue
        pos = locate(p.country, p.city, p.lat, p.lon)
        ok = 0
        nodata = 0
        proxy_reason = None
        problems = []
        worst = "ok"
        for j in jobs:
            summary["pairs"] += 1
            r = eff.get(j.key)
            if not r:
                nodata += 1
                summary["nodata"] += 1
                continue
            last_ts = max(last_ts or r["ts"], r["ts"])
            if r["status"] == "Accessible":
                ok += 1
                summary["ok"] += 1
                continue
            if is_proxy_issue(r):
                proxy_reason = r["reasons"]
                summary["proxy"] += 1
                continue
            summary["problems"] += 1
            st = "bad" if r["status"] == "Inaccessible" else "warn"
            if SEVERITY[st] > SEVERITY[worst]:
                worst = st
            b = browser.get(j.key)
            problems.append({
                "site": j.site.label,
                "mirror": j.mirror,
                "role": "основное" if j.mirror_role == "main" else "запасное",
                "page": j.page.label,
                "status": r["status"],
                "status_ru": STATUS_RU.get(r["status"], r["status"]),
                "state": st,
                "reason": r["reasons"],
                "when": fmt_time(r["ts"]),
                "quick": r.get("kind") == "quick",
                "result_id": r["id"],
                "shot_id": b["id"] if b and b.get("screenshot") else None,
                "shot": b["screenshot"] if b and b.get("screenshot") else None,
            })
        if worst == "ok":
            if proxy_reason and ok == 0 and not problems:
                worst = "proxy"
            elif nodata == len(jobs):
                worst = "nodata"
        problems.sort(key=lambda x: -SEVERITY[x["state"]])
        dots.append({
            "id": p.id,
            "country": p.country.upper(),
            "city": p.city,
            "label": p.label(),
            "lat": pos[0] if pos else None,
            "lon": pos[1] if pos else None,
            "state": worst,
            "ok": ok,
            "total": len(jobs),
            "proxy_reason": proxy_reason,
            "problems": problems,
        })

    codes = [c.upper() for c in cfg.map.highlight] or sorted({d["country"] for d in dots if d["country"]})
    countries = []
    for code in codes:
        numeric, name, lat, lon = country_info(code)
        cd = [d for d in dots if d["country"] == code]
        # Страна красная/жёлтая только из-за проблем сайтов; сбой одного прокси не красит страну,
        # если через другие прокси всё работает.
        states = {d["state"] for d in cd}
        if "bad" in states:
            state = "bad"
        elif "warn" in states:
            state = "warn"
        elif "ok" in states:
            state = "ok"
        else:
            state = "proxy" if "proxy" in states else "nodata"
        countries.append({
            "code": code, "numeric": numeric, "name": name, "lat": lat, "lon": lon, "state": state,
            "dots": len(cd), "ok_dots": sum(1 for d in cd if d["state"] == "ok"),
        })
    return {"updated": fmt_time(last_ts), "summary": summary, "countries": countries, "dots": dots}
