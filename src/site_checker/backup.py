"""Резервная копия и перенос на другой компьютер (Windows → VPS и обратно).

    site-checker backup  [--out файл.zip] [--no-screens]
    site-checker restore файл.zip [--force]

В архив попадают config.yaml, .env (пароли прокси и входа), база checks.db, отчёты по дням,
ключ сессий (чтобы после переезда никого не выкинуло со входа) и, если не указано --no-screens,
скриншоты. Базу копируем через sqlite backup API, поэтому снимок целый, даже если программа
в это время работает и пишет проверки.

Архив содержит пароли: храните его как пароли, не пересылайте в общие чаты.
"""

from __future__ import annotations

import io
import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

ROOT_FILES = ("config.yaml", ".env")
DATA_FILES = (".session_secret",)
DATA_DIRS = ("reports",)
SCREENS = "screenshots"
DB = "checks.db"
MARK = "braverave-backup.txt"


def _db_snapshot(db: Path) -> bytes:
    """Целая копия базы, даже если в неё прямо сейчас пишут."""
    with tempfile.TemporaryDirectory() as tmp:
        dst_path = Path(tmp) / DB
        src = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=30)
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return dst_path.read_bytes()


def make_backup(config_path: str | Path, data_dir: str | Path, out: str | Path | None = None,
                screens: bool = True) -> Path:
    config_path, data_dir = Path(config_path), Path(data_dir)
    root = config_path.parent
    stamp = time.strftime("%Y-%m-%d_%H-%M")
    out = Path(out) if out else root / "backup" / f"braverave-{stamp}.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MARK, f"BraveRave backup {stamp}\nconfig={config_path.name}\n")
        for name in ROOT_FILES:
            src = config_path if name == "config.yaml" else root / name
            if src.is_file():
                z.write(src, name)
        if (data_dir / DB).is_file():
            z.writestr(f"data/{DB}", _db_snapshot(data_dir / DB))
        for name in DATA_FILES:
            if (data_dir / name).is_file():
                z.write(data_dir / name, f"data/{name}")
        dirs = DATA_DIRS + ((SCREENS,) if screens else ())
        for d in dirs:
            base = data_dir / d
            if not base.is_dir():
                continue
            for f in sorted(base.rglob("*")):
                if f.is_file():
                    # Картинки уже сжаты: кладём как есть, так быстрее.
                    kind = zipfile.ZIP_STORED if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") else zipfile.ZIP_DEFLATED
                    z.write(f, f"data/{d}/{f.relative_to(base).as_posix()}", compress_type=kind)
    tmp.replace(out)
    return out


def _safe_members(z: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Только ожидаемые файлы, без ../ и абсолютных путей (архив мог прийти откуда угодно)."""
    ok = []
    for info in z.infolist():
        name = info.filename.replace("\\", "/")
        if info.is_dir() or name.startswith("/") or ".." in name.split("/") or ":" in name:
            continue
        if name in ROOT_FILES or name == MARK or name == f"data/{DB}" or name in (f"data/{n}" for n in DATA_FILES):
            ok.append(info)
        elif any(name.startswith(f"data/{d}/") for d in DATA_DIRS + (SCREENS,)):
            ok.append(info)
    return ok


def _fix_paths(db: Path) -> int:
    """Пути скриншотов, записанные на Windows (screenshots\\run_00001\\x.png), переводим в вид с /."""
    conn = sqlite3.connect(db)
    try:
        cur = conn.execute("UPDATE results SET screenshot=REPLACE(screenshot, '\\', '/') "
                           "WHERE screenshot LIKE '%\\%'")
        conn.commit()
        return cur.rowcount
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def restore_backup(archive: str | Path, config_path: str | Path, data_dir: str | Path, force: bool = False) -> list[str]:
    """Раскладывает архив по местам. Если там уже что-то есть, без --force ничего не трогает,
    с --force прежние файлы сначала откладываются в папку before-restore-<время>."""
    archive, config_path, data_dir = Path(archive), Path(config_path), Path(data_dir)
    root = config_path.parent
    with zipfile.ZipFile(archive) as z:
        members = _safe_members(z)
        names = {m.filename.replace("\\", "/") for m in members}
        if MARK not in names and "config.yaml" not in names:
            raise ValueError("это не архив BraveRave (нет config.yaml)")
        targets = {"config.yaml": config_path, ".env": root / ".env"}
        existing = [p for p in (config_path, root / ".env", data_dir / DB) if p.exists()]
        if existing and not force:
            raise FileExistsError("уже есть " + ", ".join(str(p) for p in existing) +
                                  ". Добавьте --force: текущие файлы будут отложены, а не удалены.")
        done: list[str] = []
        if existing:
            aside = root / f"before-restore-{time.strftime('%Y-%m-%d_%H-%M-%S')}"
            aside.mkdir(parents=True)
            for p in (config_path, root / ".env"):
                if p.exists():
                    shutil.copy2(p, aside / p.name)
            if data_dir.exists():
                shutil.copytree(data_dir, aside / "data", dirs_exist_ok=True)
            done.append(f"прежние файлы отложены в {aside}")
        data_dir.mkdir(parents=True, exist_ok=True)
        for m in members:
            name = m.filename.replace("\\", "/")
            if name == MARK:
                continue
            dst = targets.get(name) or data_dir / name[len("data/"):]
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(m) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out)
            done.append(name)
    if (data_dir / DB).is_file():
        fixed = _fix_paths(data_dir / DB)
        if fixed:
            done.append(f"пути скриншотов исправлены: {fixed}")
    return done


def describe(archive: str | Path) -> str:
    with zipfile.ZipFile(archive) as z:
        buf = io.StringIO()
        total = sum(i.file_size for i in z.infolist())
        shots = sum(1 for i in z.infolist() if i.filename.startswith(f"data/{SCREENS}/"))
        buf.write(f"{Path(archive).name}: {len(z.infolist())} файлов, {total / 1e6:.1f} МБ, скриншотов {shots}")
        return buf.getvalue()
