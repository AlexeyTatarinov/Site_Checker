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


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    h = urlsplit(url).netloc or url
    return h[4:] if h.startswith("www.") else h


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
            "mirrors": [],
        })
        lk["total"] += 1
        r = eff.get(j.key)
        b = browser.get(j.key)
        # Каждое зеркало по отдельности: для карточки точки на карте («какое зеркало работает»).
        item = {
            "mirror": j.mirror, "host": _host(j.mirror),
            "role": "основное" if j.mirror_role == "main" else "запасное", "role_code": j.mirror_role,
            "page": j.page.label if len(j.site.pages) > 1 else "",
            "state": "nodata", "status_ru": "ещё не проверялось", "http": None, "when": "", "reason": "",
            "result_id": None, "shot_id": b["id"] if b and b.get("screenshot") else None,
            "shot": b["screenshot"] if b and b.get("screenshot") else None,
        }
        lk["mirrors"].append(item)
        if not r:
            summary["nodata"] += 1
            lk["nodata"] += 1
            continue
        item.update({
            "status_ru": STATUS_RU.get(r["status"], r["status"]), "http": r.get("http_status"),
            "when": fmt_time(r["ts"]), "ts": r["ts"], "reason": r["reasons"], "result_id": r["id"],
            "status": r["status"],
        })
        last_ts = max(last_ts or r["ts"], r["ts"])
        if r.get("_proxy_note"):  # сейчас прокси сбоит, показываем последний подтверждённый результат
            item["proxy_note"] = r["_proxy_note"]
            summary["proxy"] += 1
            proxy_reason[j.proxy.id] = r["_proxy_note"]
        if r["status"] == "Accessible":
            item["state"] = "ok"
            summary["ok"] += 1
            lk["ok"] += 1
            continue
        if is_proxy_issue(r):
            item.update({"state": "proxy", "status_ru": "прокси не ответил"})
            summary["proxy"] += 1
            lk["proxy_down"] += 1
            proxy_reason[j.proxy.id] = r["reasons"]
            continue
        summary["problems"] += 1
        item["state"] = "bad" if r["status"] == "Inaccessible" else "warn"
        lk["problems"].append({
            "site": j.site.label,
            "mirror": j.mirror,
            "role": "основное" if j.mirror_role == "main" else "запасное", "role_code": j.mirror_role,
            "page": j.page.label,
            "status": r["status"],
            "status_ru": STATUS_RU.get(r["status"], r["status"]),
            "state": "bad" if r["status"] == "Inaccessible" else "warn",
            "reason": r["reasons"],
            "when": fmt_time(r["ts"]), "ts": r["ts"], "status": r["status"], "role_code": j.mirror_role,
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
    # Несколько прокси одной страны без города и без координат не должны лечь в одну точку:
    # раскладываем их по небольшому кругу вокруг центра страны.
    loose: dict[str, list[str]] = {}
    for p in cfg.proxies:
        if p.lat is None and not locate("", p.city):
            loose.setdefault(p.country.upper(), []).append(p.id)
    for p in cfg.proxies:
        plinks = [lk for lk in links.values() if lk["proxy"] == p.id]
        if not plinks:
            continue
        pos = locate(p.country, p.city, p.lat, p.lon)
        group = loose.get(p.country.upper(), [])
        if pos and len(group) > 1 and p.id in group:
            import math

            a = 2 * math.pi * group.index(p.id) / len(group)
            pos = (pos[0] + 3 * math.cos(a), pos[1] + 3 * math.sin(a))
        dots.append({
            "id": p.id,
            "country": p.country.upper(),
            "country_name": country_info(p.country)[1],
            "city": p.city,
            "isp": p.isp,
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

    codes = list(dict.fromkeys([c.upper() for c in cfg.map.highlight] + sorted({d["country"] for d in dots if d["country"]})))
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
        "updated_ts": last_ts,
        "summary": summary,
        "countries": countries,
        "dots": dots,
        "sites": sites,
        "links": list(links.values()),
    }


def hide_proxy_issues(snap: dict) -> dict:
    """Зрителям сбои прокси не показываем: это техническая кухня, а не доступность сайта.
    Пара, по которой нет подтверждённого результата, выглядит как «ещё нет данных» (серая)."""
    snap["summary"]["proxy"] = 0
    fix = lambda st: "nodata" if st == "proxy" else st  # noqa: E731
    for d in snap["dots"]:
        d["proxy_reason"] = None
        d["state"] = fix(d["state"])
    for c in snap["countries"]:
        c["state"] = fix(c["state"])
    for s in snap["sites"]:
        s["state"] = fix(s["state"])
    for lk in snap["links"]:
        lk["state"] = fix(lk["state"])
        lk["proxy_down"] = 0
        for m in lk["mirrors"]:
            m.pop("proxy_note", None)
            if m["state"] == "proxy":
                m.update({"state": "nodata", "reason": "", "status_ru": "нет данных", "http": None})
    return snap
