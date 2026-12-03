"""Замены доменов из Slack или вставленного текста: только ПРЕДЛОЖЕНИЯ, применяет админ.

Понимает два вида сообщений:

1. Замена: «019 → 044», «olasbet019.com -> olasbet044.com», «заменили 0.19 на 0.44».
2. Выгрузка доменов по пулам, как её пишут в Slack: живые зеркала потока («AR main olasbet019»),
   резервные DNS-пулы («резерв: 467/260/426»), транзитные домены CRM («*.xyz»).

Каждое найденное изменение становится строкой в таблице mirror_changes со статусом
proposed. Конфиг меняется только после кнопки «Применить» (status=applied): применённые
замены накладываются поверх config.yaml при каждом чтении конфига, сам файл не трогается.
Резервные и CRM-домены в проверки не попадают, они копятся в списке резерва (на будущее:
серый статус без тревог).

Защита от мусора: новый живой домен принимается, только если он похож на домен бренда
(начинается с той же основы, что и уже известные зеркала: olasbet + цифры). Случайная ссылка
из чата зеркалом не станет.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .config import Config

# ---------- разбор текста ----------

_ARROW = r"(?:-+>|=+>|→|⟶|➡️?|➔|—>|–>|\s(?:на|to|->)\s)"
_TOKEN = r"[A-Za-z0-9_./:\-]+"
_PAIR_RE = re.compile(rf"({_TOKEN})\s*{_ARROW}\s*({_TOKEN})", re.IGNORECASE)
_DOMAIN_RE = re.compile(r"^(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]{1,}$", re.IGNORECASE)
_HOST_IN_TEXT = re.compile(r"(?<![\w.-])(?:https?://)?((?:\*\.)?(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]{1,})(?![\w-])", re.I)
_LABEL_NUM = re.compile(r"^(.*?[a-z])(\d+)$", re.I)

COUNTRY_WORDS = {
    "AR": ("ar", "arg", "argentina", "аргентина"), "BR": ("br", "bra", "brazil", "brasil", "бразилия"),
    "CL": ("cl", "chile", "чили"), "MX": ("mx", "mexico", "méxico", "мексика"),
    "CO": ("co", "colombia", "колумбия"), "IN": ("in", "india", "индия"), "PE": ("pe", "peru", "перу"),
}
# Ключевые слова секций. Порядок важен: «резерв (main)» — это резерв, хоть там и есть слово main.
KIND_WORDS = (
    ("reserve", ("dns", "reserve", "reserves", "резерв", "запас", "backup", "бэкап", "бекап", "pool dns")),
    ("crm", ("crm", "transit", "транзит", "црм")),
    ("live", ("live", "stream", "поток", "живые", "живой", "актуал", "current", "сейчас", "main", "native", "app", "основн")),
)
ROLE_WORDS = {"main": ("main", "основн"), "native": ("native", "app", "натив", "приложен")}


def _clean(token: str) -> str:
    t = token.strip().strip(".,;:!?()[]{}<>\"'`*_")
    return t.split("|")[0]


def _host_of(token: str) -> str:
    t = _clean(token)
    if "://" in t:
        return (urlsplit(t).hostname or "").lower()
    return t.split("/")[0].lower()


def _unslack(text: str) -> str:
    """Slack оборачивает ссылки: <https://x.com|x.com> → https://x.com."""
    text = re.sub(r"<(https?://[^>|]+)\|[^>]*>", r"\1", text)
    return re.sub(r"<(https?://[^>]+)>", r"\1", text)


def parse_pairs(text: str) -> list[tuple[str, str]]:
    """Все пары «старое → новое» из текста, в порядке появления."""
    out = []
    for m in _PAIR_RE.finditer(_unslack(text)):
        a, b = _clean(m.group(1)), _clean(m.group(2))
        if a and b and a.lower() != b.lower() and re.search(r"[0-9.]", a + b):
            out.append((a, b))
    return out


# ---------- бренды из конфига ----------

@dataclass
class Brand:
    base: str                      # olasbet
    tlds: Counter = field(default_factory=Counter)
    schemes: Counter = field(default_factory=Counter)
    www: Counter = field(default_factory=Counter)
    sites: set[str] = field(default_factory=set)

    def url_for(self, label: str) -> str:
        """olasbet044 → http://olasbet044.com (схема, www и зона как у уже известных зеркал бренда)."""
        tld = self.tlds.most_common(1)[0][0] if self.tlds else "com"
        scheme = self.schemes.most_common(1)[0][0] if self.schemes else "https"
        www = "www." if self.www.most_common(1) and self.www.most_common(1)[0][0] else ""
        return f"{scheme}://{www}{label}.{tld}"


def _split_host(host: str) -> tuple[bool, str, str]:
    """www.9winz019.com → (True, '9winz019', 'com')."""
    host = host.lower()
    www = host.startswith("www.")
    if www:
        host = host[4:]
    label, _, tld = host.partition(".")
    return www, label, tld


def brands(cfg: Config) -> dict[str, Brand]:
    out: dict[str, Brand] = {}
    for s in cfg.sites:
        for url, _ in s.mirror_list():
            u = urlsplit(url)
            www, label, tld = _split_host(u.hostname or "")
            m = _LABEL_NUM.match(label)
            base = (m.group(1) if m else label).lower()
            if len(base) < 3:
                continue
            b = out.setdefault(base, Brand(base))
            b.tlds[tld] += 1
            b.schemes[u.scheme or "https"] += 1
            b.www[www] += 1
            b.sites.add(s.id)
    return out


def _brand_of_host(host: str, known: dict[str, Brand]) -> Brand | None:
    _, label, _ = _split_host(host)
    for base in sorted(known, key=len, reverse=True):
        if label.startswith(base):
            return known[base]
    return None


def _norm_url(u: str) -> str:
    return u.rstrip("/")


def _replace_host(url: str, new_host: str) -> str:
    u = urlsplit(url)
    netloc = new_host + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme or "https", netloc, u.path, u.query, u.fragment)).rstrip("/")


# ---------- предложения ----------

@dataclass
class Proposal:
    """Одно предложение: заменить зеркало, добавить живое или запомнить резервный/CRM-домен."""

    action: str                    # replace | add | reserve | crm
    new_url: str | None = None
    old_url: str | None = None
    sites: list[str] = field(default_factory=list)
    label: str = ""                # «AR main», «резерв (main)»
    problem: str | None = None     # если не None, это не предложение, а «не понял»
    raw: str = ""                  # что именно было написано
    candidates: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.problem is None

    @property
    def kind(self) -> str:
        return {"reserve": "reserve", "crm": "crm"}.get(self.action, "live")


def _sites_with(cfg: Config, url: str) -> list[str]:
    return [s.id for s in cfg.sites if any(_norm_url(u) == url for u, _ in s.mirror_list())]


def _resolve_pair(cfg: Config, known: dict[str, Brand], old: str, new: str, context: str = "") -> Proposal:
    p = Proposal("replace", raw=f"{old} → {new}")
    old_host = _host_of(old)
    if not old_host:
        p.problem = "не понял, какой адрес меняется"
        return p
    found: dict[str, list[str]] = {}
    exact: dict[str, list[str]] = {}
    for s in cfg.sites:
        for url, _ in s.mirror_list():
            url = _norm_url(url)
            h = (urlsplit(url).hostname or "").lower()
            bare = h[4:] if h.startswith("www.") else h
            if old_host in (h, bare):
                exact.setdefault(url, []).append(s.id)
            elif old_host in h:
                found.setdefault(url, []).append(s.id)
    found = exact or found
    if len(found) > 1 and context:
        # «OlasBet: 019 → 044» — бренд в сообщении снимает неоднозначность (019 есть и у 9winz)
        ctx = context.lower()
        named = {u: v for u, v in found.items()
                 if (b := _brand_of_host(urlsplit(u).hostname or "", known)) and b.base in ctx}
        found = named or found
    if not found:
        p.problem = f"«{old}» не найден среди зеркал"
        return p
    if len(found) > 1:
        p.problem = f"«{old}» подходит к нескольким зеркалам, напишите бренд"
        p.candidates = sorted(found)
        return p
    url, sites = next(iter(found.items()))
    host = (urlsplit(url).hostname or "").lower()
    new_clean = _clean(new)
    if "://" in new_clean:
        new_url = new_clean.rstrip("/")
    else:
        nh = _host_of(new_clean)
        new_url = _replace_host(url, nh if _DOMAIN_RE.match(nh) else host.replace(old_host, nh, 1))
    p.old_url, p.new_url, p.sites = url, new_url, sites
    brand = _brand_of_host(host, known)
    if brand and not (_brand_of_host(urlsplit(new_url).hostname or "", known) is brand):
        p.problem = f"{new_url} не похож на домен бренда {brand.base}"
    elif new_url == url:
        p.problem = "новый адрес совпадает со старым"
    elif any(_norm_url(u) == new_url for s in cfg.sites for u, _ in s.mirror_list()):
        p.problem = f"{new_url} уже есть среди зеркал"
    return p


def _line_kind(line: str) -> str | None:
    low = line.lower()
    for kind, words in KIND_WORDS:
        if any(re.search(rf"(?<![a-zа-я]){re.escape(w)}", low) for w in words):
            return kind
    return None


def _line_label(line: str) -> str:
    """«AR main olasbet019» → «AR main». Коды стран только заглавными (иначе «in», «co» ловятся в тексте)."""
    tokens = re.sub(r"[^\w\s]", " ", line).split()
    low = [t.lower() for t in tokens]
    parts = []
    for code, names in COUNTRY_WORDS.items():
        if code in tokens or any(w in names[1:] for w in low if len(w) > 3):
            parts.append(code)
    for role, names in ROLE_WORDS.items():
        if any(w.startswith(n) for w in low for n in names):
            parts.append(role)
    return " ".join(parts)


def _extract_items(text: str, known: dict[str, Brand]) -> list[tuple[str, str, str, str]]:
    """Выгрузка → [(kind, url, label, raw)] без учёта конфига."""
    items: list[tuple[str, str, str, str]] = []
    section: str | None = None
    brand: Brand | None = None
    for line in _unslack(text).splitlines():
        if not line.strip():
            continue
        if _PAIR_RE.search(line):
            continue  # строки-замены разбирает parse_pairs
        lk = _line_kind(line)
        hosts = [h.lower() for h in _HOST_IN_TEXT.findall(line)]
        low = line.lower()
        # голые метки бренда: olasbet044 (без .com)
        bare = []
        for base in known:
            for m in re.finditer(rf"(?<![\w.]){re.escape(base)}(\d+)(?![\w.])", low):
                bare.append(base + m.group(1))
        for base in known:
            if base in low:
                brand = known[base]
        if not hosts and not bare and lk:
            # заголовок секции; голые номера в той же строке («резерв: 467/260/426») разберём ниже
            section = lk
        kind = lk or section or "live"
        label = _line_label(line)
        found: list[str] = []
        for h in hosts:
            if h.startswith("*."):
                items.append(("crm", h, label, line.strip()))
                continue
            b = _brand_of_host(h, known)
            if h.endswith(".xyz") and kind == "live":
                k = "crm"
            else:
                k = kind
            scheme = (b.schemes.most_common(1)[0][0] if b and b.schemes else "https")
            found.append(h)
            items.append((k, f"{scheme}://{h}", label, line.strip()))
        for lab in bare:
            b = _brand_of_host(lab, known)
            if b:
                items.append((kind, b.url_for(lab), label, line.strip()))
        if not hosts and not bare and brand is not None and (lk or section) in ("reserve", "live"):
            # голые номера: «467/260/426», «AR main 019» — только в контексте бренда
            # «467/260/426 (main), 93 (native)»: у каждой группы через запятую своя пометка
            for seg in re.split(r"[,;]", line):
                seg_label = _line_label(seg) or label
                seg_body = re.sub(r"\([^)]*\)", " ", seg.lower())
                seg_body = re.sub(r"\b(?:ar|br|cl|mx|co|in|pe)\b", " ", seg_body)
                for n in re.findall(r"(?<![\w.])(\d{2,4})(?![\w.])", seg_body):
                    items.append((kind, brand.url_for(brand.base + n), seg_label, line.strip()))
    return items


def propose(cfg: Config, text: str) -> list[Proposal]:
    """Разбирает сообщение и превращает его в предложения относительно текущего конфига."""
    known = brands(cfg)
    out: list[Proposal] = []
    for old, new in parse_pairs(text):
        out.append(_resolve_pair(cfg, known, old, new, text))
    current = {_norm_url(u) for s in cfg.sites for u, _ in s.mirror_list()}
    seen: set[tuple[str, str]] = set()
    for kind, url, label, raw in _extract_items(text, known):
        url = _norm_url(url)
        if (kind, url) in seen:
            continue
        seen.add((kind, url))
        if kind == "live":
            if url in current:
                continue  # уже проверяем
            b = _brand_of_host(urlsplit(url).hostname or "", known)
            if not b:
                out.append(Proposal("add", new_url=url, label=label, raw=raw,
                                    problem=f"{urlsplit(url).hostname} не похож на домен ни одного бренда"))
                continue
            sites = sorted(b.sites)
            country = next((w for w in label.split() if w in COUNTRY_WORDS), None)
            if country:
                with_c = [s.id for s in cfg.sites if s.id in b.sites
                          and any(cfg.proxy(pid).country.upper() == country for pid in s.proxies)]
                sites = with_c or sites
            out.append(Proposal("add", new_url=url, sites=sites, label=label, raw=raw))
        else:
            out.append(Proposal(kind, new_url=url, label=label or ("DNS" if kind == "reserve" else "CRM"), raw=raw))
    return out


# ---------- применение ----------

def apply_changes(cfg: Config, changes: list[dict]) -> Config:
    """Накладывает применённые замены (в порядке id) на копию конфига.

    replace: старое зеркало меняется на новое во всех сайтах, где оно есть (или в sites, если указаны).
    add: новое зеркало добавляется к основным зеркалам указанных сайтов.
    reserve / crm: в проверки не попадают.
    """
    live = [c for c in changes if (c.get("action") or "replace") in ("replace", "add")]
    if not live:
        return cfg
    cfg = cfg.model_copy(deep=True)
    for ch in live:
        only = {x for x in (ch.get("sites") or "").split(",") if x}
        for s in cfg.sites:
            if only and s.id not in only:
                continue
            if (ch.get("action") or "replace") == "add":
                if not any(_norm_url(u) == ch["new_url"] for u, _ in s.mirror_list()):
                    s.mirrors.main.append(ch["new_url"])
                continue
            for lst in (s.mirrors.main, s.mirrors.backup):
                for i, u in enumerate(lst):
                    if _norm_url(u) == ch["old_url"]:
                        lst[i] = ch["new_url"]
    return cfg


def ingest(cfg: Config, storage, text: str, source: str, source_ref: str | None = None,
           author: str | None = None, ts: str | None = None, link: str | None = None) -> list[Proposal]:
    """Разбирает сообщение и записывает ПРЕДЛОЖЕНИЯ в базу (ничего не применяет).

    Сообщение с тем же source_ref повторно не обрабатывается. Предложение, которое уже ждёт
    решения или уже применено, второй раз не добавляется.
    """
    if source_ref and storage.seen_source_ref(source, source_ref):
        return []
    props = propose(cfg, text)
    pending = storage.open_change_keys()
    open_new = {k[2] for k in pending}
    added = []
    for p in props:
        key = (p.action, p.old_url or "", p.new_url or "")
        if p.ok and (key in pending or (p.action != "replace" and p.new_url in open_new)):
            continue  # такое уже предложено (например «019 → 044» и 044 в выгрузке) или применено
        pending.add(key)
        open_new.add(p.new_url or "")
        storage.add_mirror_change(
            action=p.action, kind=p.kind, sites=",".join(p.sites), label=p.label,
            old_url=p.old_url, new_url=p.new_url or p.raw,
            status="proposed" if p.ok else "unresolved",
            problem=(p.problem + (": " + ", ".join(p.candidates) if p.candidates else "")) if p.problem else None,
            source=source, source_ref=source_ref, message=text[:4000], author=author, ts=ts, link=link,
        )
        added.append(p)
    if not added and source_ref:
        # запоминаем, что сообщение уже разобрано, даже если в нём ничего не нашлось
        storage.add_mirror_change(action="none", kind="none", sites="", label="", old_url=None, new_url="",
                                  status="ignored", problem=None, source=source, source_ref=source_ref,
                                  message=text[:4000], author=author, ts=ts, link=link)
    return added
