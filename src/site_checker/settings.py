"""Страница «Настройки»: правка прокси и сайтов в форме вместо config.yaml и .env в Блокноте.

Форма работает с упрощённым видом конфига:
  прокси  → страна, город, адрес host:port, логин, пароль (секреты уходят в .env, в config.yaml ссылка ${PROXY_…})
  сайты   → название, основные и запасные зеркала, кусок заголовка вкладки, через какие прокси проверять
Остальные разделы config.yaml (расписание, правила по умолчанию, лишние поля страниц) сохраняются как были.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

from .config import Config, _expand_env, load_dotenv

_ENV_REF = re.compile(r"^\$\{([A-Z0-9_]+)\}$")


def env_name(proxy_id: str) -> str:
    return "PROXY_" + (re.sub(r"[^A-Z0-9]+", "_", proxy_id.upper()).strip("_") or "X")


def _slug(s: str, prefix: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-") or prefix
    sid, n = base, 2
    while sid in taken:
        sid, n = f"{base}-{n}", n + 1
    taken.add(sid)
    return sid


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def write_env(path: Path, updates: dict[str, str]) -> None:
    """Меняет только нужные строки .env, остальное (комментарии, пароль дашборда) не трогает."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    left = dict(updates)
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if k in left:
            lines[i] = f"{k}={left.pop(k)}"
    lines += [f"{k}={v}" for k, v in left.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for k, v in updates.items():
        os.environ[k] = v


def _split_proxy(s: str) -> tuple[str, str, str]:
    """host:port:user:pass → ("host:port", user, pass). host:port → (host:port, "", "")."""
    s = (s or "").strip()
    if not s:
        return "", "", ""
    if "://" in s and "@" not in s and s.split("://", 1)[1].count(":") >= 3:
        s = s.split("://", 1)[1]  # http://host:port:login:password
    if "://" in s:
        from urllib.parse import unquote, urlsplit

        u = urlsplit(s)
        return f"{u.hostname}:{u.port}", unquote(u.username or ""), unquote(u.password or "")
    parts = s.split(":")
    if len(parts) >= 4:
        return f"{parts[0]}:{parts[1]}", parts[2], ":".join(parts[3:])
    return s, "", ""


def normalize_line(s: str) -> str:
    """Строка прокси из генератора как есть. Меняем только запись user:pass@host:port → http://user:pass@host:port,
    чтобы программа её поняла; сам логин и пароль не трогаем."""
    s = (s or "").strip()
    if s and "://" not in s and "@" in s:
        s = "http://" + s
    return s


_ISP_RE = re.compile(r"_isp-.*?(?=_[a-z]+-|$)")


def evomi_isp(password: str, isp: str) -> str:
    """У Evomi провайдер выбирается суффиксом пароля _isp-<код>. Ставим, меняем или убираем его по полю «Провайдер»."""
    code = re.sub(r"[^a-z0-9]+", "_", (isp or "").lower()).strip("_")
    base = _ISP_RE.sub("", password)
    return f"{base}_isp-{code}" if code else base


def load_raw(config_path: Path, template: Path | None = None) -> tuple[dict, str | None]:
    """Сырой config.yaml без подстановки .env. При ошибке разбора берём шаблон и возвращаем текст ошибки."""
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) if config_path.exists() else None
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("файл должен состоять из разделов proxies:, sites: и т.д.")
        return raw or {}, None
    except Exception as e:  # noqa: BLE001
        err = f"config.yaml не читается ({e}). Ниже показан чистый шаблон, после сохранения файл будет перезаписан."
        if template and template.exists():
            return yaml.safe_load(template.read_text(encoding="utf-8")) or {}, err
        return {}, err


def to_form(raw: dict, env: dict[str, str]) -> dict:
    proxies = []
    for p in raw.get("proxies") or []:
        val = str(p.get("proxy") or "")
        m = _ENV_REF.match(val.strip())
        if m:
            val = env.get(m.group(1), "")
        addr, user, pw = _split_proxy(val)
        code = re.search(r"_isp-(.*?)(?=_[a-z]+-|$)", pw or "")
        proxies.append({
            "id": p.get("id", ""), "country": p.get("country", ""), "city": p.get("city", ""), "isp": p.get("isp", ""),
            "address": addr, "username": user, "has_password": bool(pw),
            "isp_code": code.group(1) if code else "",
            # Подсказка в поле «строка»: всё, кроме пароля (пароль на странице не показываем).
            "preview": ":".join(x for x in (addr, user, "••••••" if pw else "") if x),
        })
    sites = []
    for s in raw.get("sites") or []:
        mir = s.get("mirrors") or {}
        pages = s.get("pages") or [{}]
        sites.append({
            "id": s.get("id", ""), "name": s.get("name", ""),
            "main": "\n".join(mir.get("main") or []), "backup": "\n".join(mir.get("backup") or []),
            "title": (pages[0] or {}).get("expect_title_contains") or "",
            "proxies": list(s.get("proxies") or []),
        })
    return {"proxies": proxies, "sites": sites}


def _unchanged(old: dict, f: dict, env: dict[str, str]) -> bool:
    """Форма прислала прокси без новой строки и пароля, с тем же адресом и логином, что сохранены."""
    if (f.get("password") or "").strip() or f.get("isp_code") is not None:
        return False
    val = str(old.get("proxy") or "")
    m = _ENV_REF.match(val.strip())
    if m:
        val = env.get(m.group(1), "")
    addr, user, _ = _split_proxy(val)
    f_addr, f_user, _ = _split_proxy(f.get("address") or "")
    return f_addr == addr and ((f.get("username") or "").strip() or f_user) == user


def _lines(text: str) -> list[str]:
    out = []
    for ln in re.split(r"[\s,;]+", text or ""):
        ln = ln.strip()
        if not ln:
            continue
        if "://" not in ln:
            ln = "https://" + ln
        out.append(ln.rstrip("/"))
    return out


def apply_form(raw: dict, form: dict, env: dict[str, str]) -> tuple[dict, dict[str, str]]:
    """Собирает новый config (сырой, со ссылками ${…}) и строки для .env из данных формы."""
    old_proxies = {p.get("id"): p for p in raw.get("proxies") or []}
    old_sites = {s.get("id"): s for s in raw.get("sites") or []}
    env_updates: dict[str, str] = {}
    taken: set[str] = set()
    key_map: dict[str, str] = {}  # ключ прокси в форме (у новых "new-3") → его id в config.yaml
    proxies = []
    if "proxies" not in form:  # страница «Сайты» шлёт только сайты: прокси остаются как были
        proxies = [dict(p) for p in raw.get("proxies") or []]
        for p in proxies:
            key_map[p.get("id")] = p.get("id")
    for i, f in enumerate(form.get("proxies") or []):
        country = (f.get("country") or "").strip().upper()
        city = (f.get("city") or "").strip()
        pid = (f.get("id") or "").strip()
        if pid and pid not in taken:
            taken.add(pid)
        else:
            pid = _slug(f"{country}-{city}" if city else f"{country or 'proxy'}-{i + 1}", "proxy", taken)
        old = old_proxies.get(f.get("id")) or {}
        line = normalize_line(f.get("line") or "")
        addr, user, pw = _split_proxy(f.get("address") or "")
        user = (f.get("username") or "").strip() or user
        pw = (f.get("password") or "").strip() or pw
        item = {k: v for k, v in old.items() if k in ("lat", "lon")}
        item.update({"id": pid, "country": country})
        if city:
            item["city"] = city
        isp = (f.get("isp") or "").strip()
        if isp:
            item["isp"] = isp
        prev = str(old.get("proxy") or "")
        m = _ENV_REF.match(prev.strip())
        if old and not line and _unchanged(old, f, env):
            # Прокси не меняли: оставляем запись как есть (и строку в .env, и прокси прямо в config.yaml).
            item["proxy"] = old.get("proxy", "")
        elif line:
            # Строка из генератора провайдера: сохраняем как есть, ничего не дописываем.
            var = m.group(1) if m else env_name(pid)
            env_updates[var] = line
            item["proxy"] = "${" + var + "}"
        elif not addr:
            item["proxy"] = ""
        else:
            if not pw:  # пароль не меняли: берём прежний (или у прокси, с которого сделана копия)
                src = old if old else (old_proxies.get(f.get("copy_from")) or {})
                sp = str(src.get("proxy") or "")
                sm = _ENV_REF.match(sp.strip())
                _, _, pw = _split_proxy(env.get(sm.group(1), "") if sm else sp)
            code = f.get("isp_code")
            if code is not None and pw:  # код ISP Evomi трогаем, только если его меняли в конструкторе
                pw = evomi_isp(pw, code)
            var = m.group(1) if m else env_name(pid)  # прежнее имя строки в .env, если было
            env_updates[var] = ":".join(x for x in (addr, user, pw) if x) if user else addr
            item["proxy"] = "${" + var + "}"
        proxies.append(item)
        key_map[f.get("_key") or f.get("id") or pid] = pid
        key_map[pid] = pid

    ids = [p["id"] for p in proxies]
    staken: set[str] = set()
    sites = []
    if "sites" not in form:  # страница «Прокси» шлёт только прокси: у сайтов убираем удалённые прокси
        for s in raw.get("sites") or []:
            s = dict(s)
            s["proxies"] = [key_map.get(x, x) for x in (s.get("proxies") or []) if key_map.get(x, x) in ids]
            sites.append(s)
        # Привязки из окна прокси: {"attach": {"<ключ прокси>": ["id сайта", …]}}
        for key, sids in (form.get("attach") or {}).items():
            pid = key_map.get(key)
            if not pid:
                continue
            for s in sites:
                has = pid in s["proxies"]
                if s.get("id") in sids and not has:
                    s["proxies"].append(pid)
                elif s.get("id") not in sids and has:
                    s["proxies"].remove(pid)
    for i, f in enumerate(form.get("sites") or []):
        name = (f.get("name") or "").strip()
        main, backup = _lines(f.get("main", "")), _lines(f.get("backup", ""))
        if not name and not main and not backup:
            continue  # пустая карточка
        sid = (f.get("id") or "").strip()
        if sid and sid not in staken:
            staken.add(sid)
        else:
            sid = _slug(name, f"site-{i + 1}", staken)
        old = old_sites.get(f.get("id")) or {}
        pages = [dict(p or {}) for p in (old.get("pages") or [{"path": "/", "min_text_length": 200}])]
        title = (f.get("title") or "").strip()
        if title:
            pages[0]["expect_title_contains"] = title
        else:
            pages[0].pop("expect_title_contains", None)
        if "proxies" in f:  # ровно то, что отмечено в форме
            sel = list(dict.fromkeys(key_map[k] for k in f["proxies"] if k in key_map))
        else:
            sel = list(old.get("proxies") or ids)
        item = {k: v for k, v in old.items() if k not in ("id", "name", "mirrors", "pages", "proxies")}
        mirrors = {"main": main}
        if backup:
            mirrors["backup"] = backup
        item.update({"id": sid, "name": name or sid, "mirrors": mirrors, "pages": pages, "proxies": sel})
        sites.append(item)

    new = {k: v for k, v in raw.items() if k not in ("proxies", "sites")}
    new["proxies"] = proxies
    new["sites"] = sites
    return new, env_updates


def _write_config(config_path: Path, new: dict) -> None:
    if config_path.exists():
        config_path.with_suffix(".yaml.bak").write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    header = ("# Этот файл можно править на дашборде: страница «Настройки».\n"
              "# Логины и пароли прокси лежат в .env, здесь только ссылки ${PROXY_…}.\n")
    config_path.write_text(header + yaml.safe_dump(new, allow_unicode=True, sort_keys=False), encoding="utf-8")


def set_paused(config_path: Path, paused: bool) -> None:
    raw, err = load_raw(config_path)
    if err:
        raise ValueError(err)
    raw.setdefault("schedule", {})["paused"] = bool(paused)
    _write_config(config_path, raw)


def apply_checks(raw: dict, checks: dict) -> list[str]:
    """Раздел «Проверки» формы → schedule / defaults / cost в config.yaml."""
    if not checks:
        return []
    sch = dict(raw.get("schedule") or {})
    dfl = dict(raw.get("defaults") or {})
    cost = dict(raw.get("cost") or {})
    try:
        sch["paused"] = bool(checks.get("paused"))
        sch["quick_interval_min"] = max(0, int(checks.get("quick_interval_min") or 0))
        sch["alarm_enabled"] = bool(checks.get("alarm_enabled"))
        sch["alarm_cooldown_min"] = max(5, int(checks.get("alarm_cooldown_min") or 60))
        if "proxy_alert_min" in checks:
            sch["proxy_alert_min"] = max(0, int(checks.get("proxy_alert_min") or 0))
        every = str(checks.get("full_every_h") or "0")
        if every == "custom":
            sch["times"] = [t.strip() for t in str(checks.get("full_times") or "").replace(";", ",").split(",") if t.strip()]
        else:
            h = int(every)
            sch["times"] = [f"{x:02d}:00" for x in range(0, 24, h)] if h > 0 else []
        ah = (checks.get("active_from") or "", checks.get("active_to") or "")
        sch["active_hours"] = f"{ah[0]}-{ah[1]}" if checks.get("limit_hours") and all(ah) else ""
        if checks.get("timezone"):
            sch["timezone"] = str(checks["timezone"])
        dfl["quick_max_kb"] = max(20, int(checks.get("quick_max_kb") or 200))
        dfl["retries"] = max(0, min(3, int(checks.get("retries") or 0)))
        cost["price_per_gb"] = float(checks.get("price_per_gb") or 0.49)
        cost["multiplier"] = max(1.0, float(checks.get("multiplier") or 1))
    except (TypeError, ValueError) as e:
        return [f"Проверки: неверное число ({e})"]
    raw["schedule"], raw["defaults"], raw["cost"] = sch, dfl, cost
    return []


def save(config_path: Path, form: dict, template: Path | None = None) -> list[str]:
    """Проверяет и сохраняет. Возвращает список ошибок (пустой = сохранено)."""
    env_path = config_path.parent / ".env"
    load_dotenv(env_path)
    env = read_env(env_path)
    raw, _ = load_raw(config_path, template)
    new, env_updates = apply_form(raw, form, env)

    errors = apply_checks(new, form.get("checks") or {})
    # Сайт без прокси можно сохранить (он просто не проверяется, на странице «Сайты» это видно),
    # а пустые списки нужны, чтобы сначала завести прокси, а потом сайты.
    for s in new["sites"]:
        mir = s.get("mirrors") or {}
        if not mir.get("main") and not mir.get("backup"):
            errors.append(f"У сайта «{s.get('name') or s.get('id')}» нет ни одного зеркала.")
    for p, f in zip(new["proxies"], form.get("proxies") or []):
        addr = _split_proxy(f.get("address") or "")[0]
        if addr and not re.fullmatch(r"[^\s:/]+:\d{1,5}", addr):
            errors.append(f"Прокси {p['id']}: адрес должен быть вида host:port, например core-residential.evomi.com:1000")
    for f in form.get("proxies") or []:
        line = normalize_line(f.get("line") or "")
        if line:
            try:
                from .config import Proxy

                pr = Proxy(id="x", proxy=line)
                if not (pr.host and pr.port and pr.username and pr.password):
                    raise ValueError("нет логина или пароля")
            except Exception as e:  # noqa: BLE001
                errors.append(f"Прокси {f.get('country') or ''} {f.get('isp') or ''}: строка не разбирается ({e}). "
                              "Нужен вид host:port:логин:пароль или http://логин:пароль@host:port")
    if errors:
        return errors
    try:
        old_env = dict(os.environ)
        os.environ.update(env_updates)
        Config.model_validate(_expand_env(new))
    except Exception as e:  # noqa: BLE001
        os.environ.clear()
        os.environ.update(old_env)
        return [f"Ошибка в настройках: {e}"]
    acc = form.get("access") or {}
    for key, var in (("admin_user", "ADMIN_USER"), ("viewer_user", "VIEWER_USER")):
        v = (acc.get(key) or "").strip()
        if v:
            env_updates[var] = v
    from . import auth

    names = {"ADMIN_USER": env_updates.get("ADMIN_USER") or auth.admin_user(),
             "VIEWER_USER": env_updates.get("VIEWER_USER") or auth.viewer_user()}
    for key, var, who in (("admin_password", "ADMIN_PASSWORD", "администратора / admin"),
                          ("viewer_password", "VIEWER_PASSWORD", "зрителя / viewer")):
        v = acc.get(key) or ""
        if v:
            user = names["ADMIN_USER" if var == "ADMIN_PASSWORD" else "VIEWER_USER"]
            if auth.weak_password(v, user):
                return [f"Пароль {who} слишком простой: нужно от 8 символов, и буквы, и цифры, не совпадать с логином "
                        "и не быть из частых (password1, qwerty123). / Password is too weak: 8+ characters, letters "
                        "and digits, not the login and not a common one."]
            if len(v) > 200 or any(c in v for c in "\r\n\0"):
                return ["Пароль содержит недопустимые символы. / Password has invalid characters."]
            env_updates[var] = v
    if acc.get("admin_password") and acc.get("admin_password") == acc.get("viewer_password"):
        return ["Пароли администратора и зрителя должны отличаться. / Admin and viewer passwords must differ."]
    for var in ("ADMIN_USER", "VIEWER_USER"):
        if var in env_updates and (len(env_updates[var]) > 60 or any(c in env_updates[var] for c in "\r\n\0=")):
            return ["Логин содержит недопустимые символы. / Login has invalid characters."]
    if env_updates:
        write_env(env_path, env_updates)
    _write_config(config_path, new)
    return []
