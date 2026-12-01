"""Снимок состояния для дашборда: точки прокси на карте, связи «прокси ↔ бренд», тревоги.

Один и тот же формат используется для живых данных, для машины времени (состояние на любой час)
и для ежедневных отчётов (24 снимка за день).
"""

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
# Чем больше, тем хуже.
SEVERITY = {"ok": 0, "nodata": 1, "proxy": 2, "warn": 3, "bad": 4}


def _worst(states) -> str:
    states = set(states)
    for s in ("bad", "warn"):
        if s in states:
            return s
    if "ok" in states:
        return "ok"
    if "proxy" in states:
        return "proxy"
    return "nodata"


def build_map(cfg: Config, storage: Storage, fmt_time, at: str | None = None) -> dict:
    eff = storage.effective_latest(at)
    browser = {(r["site_id"], r["mirror"], r["page"], r["proxy_id"]): r
               for r in storage.latest_results(("full", "alarm"), at)}

    summary = {"pairs": 0, "ok": 0, "problems": 0, "proxy": 0, "nodata": 0}
    last_ts = None
    # Связь «прокси × бренд»: все зеркала и страницы бренда через этот прокси.
    links: dict[tuple[str, str], dict] = {}
    proxy_reason: dict[str, str] = {}

    for j in cfg.jobs():
        summary["pairs"] += 1
        lk = links.setdefault((j.proxy.id, j.site.id), {
            "proxy": j.proxy.id, "site": j.site.id, "ok": 0, "total": 0, "proxy_down": 0, "nodata": 0, "problems": [],
        })
        lk["total"] += 1
        r = eff.get(j.key)
        if not r:
            summary["nodata"] += 1
            lk["nodata"] += 1
            continue
        last_ts = max(last_ts or r["ts"], r["ts"])
        if r["status"] == "Accessible":
            summary["ok"] += 1
            lk["ok"] += 1
            continue
        if is_proxy_issue(r):
            summary["proxy"] += 1
            lk["proxy_down"] += 1
            proxy_reason[j.proxy.id] = r["reasons"]
            continue
        summary["problems"] += 1
        b = browser.get(j.key)
        lk["problems"].append({
            "site": j.site.label,
            "mirror": j.mirror,
            "role": "основное" if j.mirror_role == "main" else "запасное",
            "page": j.page.label,
            "status": r["status"],
            "status_ru": STATUS_RU.get(r["status"], r["status"]),
            "state": "bad" if r["status"] == "Inaccessible" else "warn",
            "reason": r["reasons"],
            "when": fmt_time(r["ts"]),
            "quick": r.get("kind") == "quick",
            "result_id": r["id"],
            "shot_id": b["id"] if b and b.get("screenshot") else None,
            "shot": b["screenshot"] if b and b.get("screenshot") else None,
        })

    for lk in links.values():
        if lk["problems"]:
            lk["state"] = _worst(p["state"] for p in lk["problems"])
        elif lk["ok"]:
            lk["state"] = "ok"
        elif lk["proxy_down"]:
            lk["state"] = "proxy"
        else:
            lk["state"] = "nodata"
        lk["problems"].sort(key=lambda x: -SEVERITY[x["state"]])

    dots = []
    for p in cfg.proxies:
        plinks = [lk for lk in links.values() if lk["proxy"] == p.id]
        if not plinks:
            continue
        pos = locate(p.country, p.city, p.lat, p.lon)
        dots.append({
            "id": p.id,
            "country": p.country.upper(),
            "country_name": country_info(p.country)[1],
            "city": p.city,
            "label": p.label(),
            "lat": pos[0] if pos else None,
            "lon": pos[1] if pos else None,
            "state": _worst(lk["state"] for lk in plinks),
            "ok": sum(lk["ok"] for lk in plinks),
            "total": sum(lk["total"] for lk in plinks),
            "proxy_reason": proxy_reason.get(p.id),
            "sites": [lk["site"] for lk in plinks],
        })

    sites = []
    for s in cfg.sites:
        slinks = [lk for lk in links.values() if lk["site"] == s.id]
        sites.append({
            "id": s.id, "label": s.label,
            "state": _worst(lk["state"] for lk in slinks),
            "ok": sum(lk["ok"] for lk in slinks), "total": sum(lk["total"] for lk in slinks),
            "mirrors": len(s.mirror_list()),
        })

    codes = [c.upper() for c in cfg.map.highlight] or sorted({d["country"] for d in dots if d["country"]})
    countries = []
    for code in codes:
        numeric, name, lat, lon = country_info(code)
        cd = [d for d in dots if d["country"] == code]
        countries.append({
            "code": code, "numeric": numeric, "name": name, "lat": lat, "lon": lon,
            "state": _worst(d["state"] for d in cd), "dots": len(cd),
            "ok_dots": sum(1 for d in cd if d["state"] == "ok"),
        })
    return {
        "at": at,
        "updated": fmt_time(last_ts),
        "summary": summary,
        "countries": countries,
        "dots": dots,
        "sites": sites,
        "links": list(links.values()),
    }
