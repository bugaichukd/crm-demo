"""Зберігання чеків у файловій системі.

Раніше тут був MinIO — він потрібен був, щоб віддавати зображення моделі
розпізнавання. Без AI чеки просто зберігаються, і папки на диску достатньо.

Розкладка: <STORAGE_DIR>/2026/08/<sha256>.jpg
Ключ будується з хеша, тому однаковий файл фізично зберігається один раз,
скільки б разів його не надсилали.
"""

import hashlib
import shutil
from datetime import datetime, timezone
from pathlib import Path

from fxcore.config import settings
from fxcore.logging import get_logger

log = get_logger(__name__)


def _root() -> Path:
    return Path(settings.storage_dir)


def ensure_storage() -> None:
    """Створює кореневу теку. Викликається на старті застосунку."""
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    log.info("storage.ready", path=str(root.resolve()))


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_key(sha256: str, ext: str, when: datetime | None = None) -> str:
    """'2026/08/<sha>.jpg' — розкладка по місяцях спрощує чистку старих файлів."""
    when = when or datetime.now(timezone.utc)
    return f"{when:%Y/%m}/{sha256}{ext}"


def path_for(key: str) -> Path:
    return _root() / key


def put_bytes(data: bytes, key: str, content_type: str = "") -> str:
    """Записує файл. Якщо такий уже є — не перезаписує (ключ = хеш вмісту)."""
    target = path_for(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return key
    # запис через тимчасовий файл: обірваний запис не лишить биті дані
    tmp = target.with_suffix(target.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(target)
    return key


def get_bytes(key: str) -> bytes:
    return path_for(key).read_bytes()


def exists(key: str) -> bool:
    return path_for(key).exists()


def remove(key: str) -> None:
    p = path_for(key)
    if p.exists():
        p.unlink()


def disk_usage() -> dict:
    """Скільки місця займають чеки — для звіту й моніторингу."""
    root = _root()
    if not root.exists():
        return {"files": 0, "bytes": 0}
    files = [p for p in root.rglob("*") if p.is_file() and not p.name.endswith(".part")]
    return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}


def free_space_bytes() -> int:
    return shutil.disk_usage(_root()).free


def ping() -> bool:
    """Перевірка для health-check: тека існує й доступна на запис."""
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    probe = root / ".write_test"
    probe.write_text("ok", encoding="utf-8")
    probe.unlink()
    return True
