"""Замены зеркал на лету: «0.19 → 0.44» из Slack, Telegram или вставленного текста.

Сообщение разбирается на пары «старое → новое». Каждая пара сопоставляется с зеркалами
из config.yaml: старое должно однозначно указывать на одно зеркало. Новое может быть полным
доменом (заменяет хост целиком) или фрагментом (заменяет совпавшую часть старого хоста).

Сами замены хранятся в базе (таблица mirror_changes) и накладываются поверх config.yaml
при каждом чтении конфига, так что config.yaml руками править не нужно, а любую замену
можно откатить.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .config import Config

# Стрелки и слова-связки между старым и новым адресом.
_ARROW = r"(?:-+>|=+>|→|⟶|➡️?|➔|—>|–>|\s(?:на|to|->)\s)"
_TOKEN = r"[A-Za-z0-9_./:\-]+"
_PAIR_RE = re.compile(rf"({_TOKEN})\s*{_ARROW}\s*({_TOKEN})", re.IGNORECASE)
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]{1,}$", re.IGNORECASE)


def _clean(token: str) -> str:
    t = token.strip().strip(".,;:!?()[]{}<>\"'`*_")
    # Slack оборачивает ссылки: <https://x.com|x.com>
    t = t.split("|")[0]
    return t


def _host_of(token: str) -> str:
    t = _clean(token)
    if "://" in t:
        return (urlsplit(t).hostname or "").lower()
    return t.split("/")[0].lower()


def parse_pairs(text: str) -> list[tuple[str, str]]:
    """Все пары «старое → новое» из текста, в порядке появления."""
    text = re.sub(r"<(https?://[^>|]+)\|[^>]*>", r"\1", text)  # разворачиваем ссылки Slack
    text = re.sub(r"<(https?://[^>]+)>", r"\1", text)
    out = []
    for m in _PAIR_RE.finditer(text):
        a, b = _clean(m.group(1)), _clean(m.group(2))
        if a and b and a.lower() != b.lower() and re.search(r"[0-9.]", a + b):
            out.append((a, b))
    return out


@dataclass
class Resolved:
    """Результат сопоставления одной пары с конфигом."""

    old_token: str
    new_token: str
    site_id: str | None = None
    role: str | None = None
    old_url: str | None = None
    new_url: str | None = None
    problem: str | None = None
    candidates: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.problem is None


def _replace_host(url: str, new_host: str) -> str:
    u = urlsplit(url)
    netloc = new_host + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme or "https", netloc, u.path, u.query, u.fragment)).rstrip("/")


def resolve_pair(cfg: Config, old: str, new: str) -> Resolved:
    res = Resolved(old, new)
    old_host = _host_of(old)
    if not old_host:
        res.problem = "не понял, какой адрес меняется"
        return res
    exact, partial = [], []
    for s in cfg.sites:
        for url, role in s.mirror_list():
            h = (urlsplit(url).hostname or "").lower()
            if h == old_host:
                exact.append((s, url, role, h))
            elif old_host in h:
                partial.append((s, url, role, h))
    found = exact or partial
    if not found:
        res.problem = f"«{old}» не найден среди зеркал"
        return res
    if len(found) > 1:
        res.problem = f"«{old}» подходит к нескольким зеркалам"
        res.candidates = [u for _, u, _, _ in found]
        return res
    site, url, role, host = found[0]
    res.site_id, res.role, res.old_url = site.id, role, url
    new_clean = _clean(new)
    if "://" in new_clean:
        res.new_url = new_clean.rstrip("/")
    else:
        new_host = _host_of(new_clean)
        if _DOMAIN_RE.match(new_host):
            res.new_url = _replace_host(url, new_host)
        else:
            res.new_url = _replace_host(url, host.replace(old_host, new_host, 1))
    if res.new_url == res.old_url:
        res.problem = "новый адрес совпадает со старым"
    else:
        taken = {u for s in cfg.sites for u, _ in s.mirror_list()}
        if res.new_url in taken:
            res.problem = f"{res.new_url} уже есть среди зеркал"
    return res


def resolve_text(cfg: Config, text: str) -> list[Resolved]:
    """Разбирает сообщение и сопоставляет пары с конфигом, учитывая замены внутри самого сообщения."""
    out = []
    for old, new in parse_pairs(text):
        r = resolve_pair(cfg, old, new)
        out.append(r)
        if r.ok:  # следующая пара в том же сообщении видит уже обновлённый список
            cfg = apply_changes(cfg, [{"site_id": r.site_id, "old_url": r.old_url, "new_url": r.new_url}])
    return out


def apply_changes(cfg: Config, changes: list[dict]) -> Config:
    """Накладывает замены (в порядке id) на копию конфига. Замены, чьё старое зеркало уже исчезло, пропускаются."""
    if not changes:
        return cfg
    cfg = cfg.model_copy(deep=True)
    sites = {s.id: s for s in cfg.sites}
    for ch in changes:
        s = sites.get(ch["site_id"])
        if not s:
            continue
        for lst in (s.mirrors.main, s.mirrors.backup):
            for i, u in enumerate(lst):
                if u.rstrip("/") == ch["old_url"]:
                    lst[i] = ch["new_url"]
    return cfg


def ingest(cfg: Config, storage, text: str, source: str, source_ref: str | None = None,
           author: str | None = None, ts: str | None = None) -> list[Resolved]:
    """Разбирает сообщение и записывает замены в базу. cfg: текущий конфиг с уже наложенными заменами.

    Сообщение с тем же source_ref повторно не обрабатывается (Slack может отдать его дважды).
    Пары, которые не удалось однозначно сопоставить, сохраняются как unresolved: их видно на дашборде.
    """
    if source_ref and storage.seen_source_ref(source, source_ref):
        return []
    results = resolve_text(cfg, text)
    for r in results:
        storage.add_mirror_change(
            site_id=r.site_id, role=r.role,
            old_url=r.old_url or r.old_token, new_url=r.new_url or r.new_token,
            status="applied" if r.ok else "unresolved",
            problem=(r.problem + (": " + ", ".join(r.candidates) if r.candidates else "")) if r.problem else None,
            source=source, source_ref=source_ref, message=text, author=author, ts=ts,
        )
    return results
