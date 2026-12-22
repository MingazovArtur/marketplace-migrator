"""Хранилище эталонных шаблонов: index.json + файлы XLSX, мультиплатформенное,
с умным фолбэком поиска (точное совпадение → лист категории → универсальный → первый)."""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from core.exceptions import AppException

# R58: user_id-резолюция (личный шаблон приоритетнее общего эталона).
# Верхнего цикла нет: _user_store импортирует _storage ТОЛЬКО лениво
# (внутри функций), а этот импорт нужен на уровне модуля.
from services.template_filler import _user_store
from services.template_filler._common import UNIVERSAL_NAMES, _slug
from services.template_filler._sheet_scan import _find_data_sheet, _find_header_row
from services.xlsx_safe import UnsafeZipError, open_safe_workbook

logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(os.getenv("OZON_TEMPLATES_DIR", "/app/templates/ozon"))
INDEX_PATH = TEMPLATES_DIR / "index.json"


def _storage_unavailable(exc: OSError) -> AppException:
    """OSError записи эталона → 503 TEMPLATE_STORAGE_UNAVAILABLE (R42).

    Причина бага: контейнеры работают под non-root `app` (R29), а volume
    ozon_templates, созданный до этого раунда, хранит root-owned файлы —
    write_bytes падал сырым PermissionError (500 + простыня трейсбэка).
    Теперь — человекочитаемый конверт с инструкцией; права чинит стартовый
    сервис volumes_fix (docker-compose*.yml) при следующем `docker compose up`.
    """
    return AppException(
        message=(
            f"Каталог эталонных шаблонов недоступен для записи: {TEMPLATES_DIR} "
            "(файлы принадлежат root после перехода на non-root контейнеры). "
            "Перезапустите стек: docker compose up -d — стартовый сервис volumes_fix "
            "исправит права на volume. При ручном запуске: chown -R app:app <каталог>."
        ),
        status_code=503,
        error_code="TEMPLATE_STORAGE_UNAVAILABLE",
        details={"dir": str(TEMPLATES_DIR), "errno": exc.errno},
    )


def _make_key(platform: str, category_name: str) -> str:
    return f"{(platform or 'ozon').lower().strip()}::{(category_name or '').strip()}"


def _parse_key(raw_key: str, meta: dict) -> tuple[str, str]:
    if "::" in raw_key:
        pl, cat = raw_key.split("::", 1)
        return pl.lower().strip(), cat.strip()
    pl = (meta.get("platform") or "ozon").lower().strip()
    return pl, raw_key.strip()


def _load_index() -> dict[str, dict]:
    """Читает index.json с поддержкой мультиплатформенности и обратной совместимости."""
    if not INDEX_PATH.exists():
        return {}
    try:
        raw = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for k, val in (raw or {}).items():
        if isinstance(val, str):
            pl, cat = _parse_key(k, {})
            norm_key = _make_key(pl, cat)
            out[norm_key] = {
                "platform": pl,
                "category_name": cat,
                "file": val,
                "uploaded_at": None,
                "uploaded_by": None,
                "columns": None,
            }
        elif isinstance(val, dict) and val.get("file"):
            pl, cat = _parse_key(k, val)
            cat_name = val.get("category_name") or cat
            norm_key = _make_key(pl, cat_name)
            out[norm_key] = {
                "platform": pl,
                "category_name": cat_name,
                "file": val.get("file"),
                "uploaded_at": val.get("uploaded_at"),
                "uploaded_by": val.get("uploaded_by"),
                "columns": val.get("columns"),
                # R58: дедуп по наполнению. У записей до R58 поля нет —
                # fingerprint снимается лениво (_dedup.find_duplicate)
                "content_hash": val.get("content_hash"),
            }
    return out


def _save_index(index: dict[str, dict]) -> None:
    """Атомарная запись индекса (R60/N3): tmp-файл + os.replace."""
    try:
        TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        tmp = INDEX_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, INDEX_PATH)
    except OSError as e:
        raise _storage_unavailable(e) from e


def _count_columns(data: bytes) -> int | None:
    """Число непустых колонок в строке заголовков шаблона."""
    try:
        # R58: контейнер проверяется на zip-бомбу до openpyxl (аудит R56)
        wb = open_safe_workbook(data, read_only=True)
        try:
            ws = _find_data_sheet(wb)
            row = _find_header_row(ws) or 2
            return sum(1 for c in ws[row] if c.value not in (None, ""))
        finally:
            wb.close()
    except Exception:
        return None


# ==================== Поиск эталона с умным фолбэком ====================


def _resolve_template_meta(category_name: str | None, platform: str = "ozon") -> dict | None:
    """
    Ищет подходящий эталонный шаблон для площадки:
      1. Точное совпадение (platform, category_name).
      2. Совпадение по конечному типу категории («Одежда / Футболки» -> «Футболки»).
      3. Универсальный шаблон площадки («Универсальный», «Общий», «Все категории»).
      4. Фолбэк: первый доступный шаблон этой площадки.
    """
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip()
    idx = _load_index()

    platform_templates: list[dict] = []
    for meta in idx.values():
        if meta.get("platform") == pl and (TEMPLATES_DIR / meta["file"]).exists():
            platform_templates.append(meta)

    if not platform_templates:
        return None

    if cat:
        for m in platform_templates:
            if m["category_name"].lower() == cat.lower():
                return m

        cat_leaf = cat.split("/")[-1].strip().lower()
        for m in platform_templates:
            m_leaf = m["category_name"].split("/")[-1].strip().lower()
            if cat_leaf and m_leaf == cat_leaf:
                return m

    for m in platform_templates:
        if m["category_name"].strip().lower() in UNIVERSAL_NAMES:
            return m

    return platform_templates[0]


# ==================== Публичный API хранилища ====================


def has_official_template(
    category_name: str = "", platform: str = "ozon", user_id: int | None = None
) -> bool:
    """Есть ли пригодный шаблон для выгрузки (R58: личный → общий)."""
    if user_id is not None and _user_store.has_user_template(user_id, category_name, platform):
        return True
    return _resolve_template_meta(category_name, platform) is not None


def template_path(
    category_name: str = "", platform: str = "ozon", user_id: int | None = None
) -> Path | None:
    """Путь до шаблона для выгрузки. R58: личный шаблон пользователя
    приоритетнее общего эталона (влияет только на экспорт владельца)."""
    if user_id is not None:
        p = _user_store.user_template_path(user_id, category_name, platform)
        if p:
            return p
    meta = _resolve_template_meta(category_name, platform)
    if not meta:
        return None
    p = TEMPLATES_DIR / meta["file"]
    return p if p.exists() else None


def get_template_meta(
    category_name: str = "", platform: str = "ozon", user_id: int | None = None
) -> dict | None:
    """Метаданные эффективного шаблона (какой реально сработает при выгрузке)."""
    if user_id is not None:
        m = _user_store.get_user_template_meta(user_id, category_name, platform)
        if m:
            return m
    return _resolve_template_meta(category_name, platform)


def list_official_templates(platform: str | None = None) -> list[dict]:
    """Метаданные всех эталонов (опционально отфильтрованные по площадке)."""
    idx = _load_index()
    res = []
    pl_filter = platform.lower().strip() if platform else None
    for meta in idx.values():
        if pl_filter and meta.get("platform") != pl_filter:
            continue
        if (TEMPLATES_DIR / meta["file"]).exists():
            res.append(meta)
    return sorted(res, key=lambda x: (x.get("platform") or "ozon", x.get("category_name") or ""))


def list_template_names(platform: str | None = None) -> list[str]:
    return [t["category_name"] for t in list_official_templates(platform=platform)]


def read_template_bytes(category_name: str, platform: str = "ozon") -> bytes | None:
    idx = _load_index()
    exact = idx.get(_make_key(platform, category_name))
    if exact and (TEMPLATES_DIR / exact["file"]).exists():
        return (TEMPLATES_DIR / exact["file"]).read_bytes()
    p = template_path(category_name, platform=platform)
    return p.read_bytes() if p else None


def save_official_template(
    category_name: str,
    data: bytes,
    uploaded_by: str | None = None,
    platform: str = "ozon",
    content_hash: str | None = None,
) -> dict:
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip() or "Универсальный (все категории)"

    idx = _load_index()
    key = _make_key(pl, cat)
    fname = f"{pl}_{_slug(cat)}.xlsx"

    owner = next((k for k, m in idx.items() if m["file"] == fname), None)
    if owner and owner != key:
        fname = f"{pl}_{_slug(cat)}_{abs(hash(key)) % 10000}.xlsx"

    try:
        # R42: PermissionError (root-owned volume R29) → 503 с инструкцией,
        # а не сырой 500 с трейсбеком
        (TEMPLATES_DIR / fname).write_bytes(data)
    except OSError as e:
        logger.error("Запись эталона %s в %s не удалась: %s", fname, TEMPLATES_DIR, e)
        raise _storage_unavailable(e) from e
    meta = {
        "platform": pl,
        "category_name": cat,
        "file": fname,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "uploaded_by": uploaded_by,
        "columns": _count_columns(data),
        "content_hash": content_hash,
    }
    idx[key] = meta
    _save_index(idx)
    logger.info(
        f"💾 Эталон [{pl}] сохранён: '{cat}' → {fname} "
        f"(колонок: {meta['columns']}, загрузил: {uploaded_by})"
    )
    return meta


def get_official_template_exact(category_name: str, platform: str = "ozon") -> dict | None:
    """ТОЧНАЯ запись индекса по (platform, category), без фолбэков
    резолюции — для replace (R60/N3). Ключ регистронезависим."""
    idx = _load_index()
    key = _make_key(platform, category_name)
    if key in idx:
        return idx[key]
    for k, meta in idx.items():
        if k.lower() == key.lower():
            return meta
    return None


def replace_official_template(
    category_name: str,
    data: bytes,
    uploaded_by: str | None = None,
    platform: str = "ozon",
    content_hash: str | None = None,
) -> dict:
    """Атомарная замена существующего эталона (R60/N3, админ-полоса).

    Зеркалит replace_user_template: новый файл → атомарный индекс →
    удаление старого файла. Квоты у админ-полосы нет (другой risk-профиль)."""
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip() or "Универсальный (все категории)"

    idx = _load_index()
    key = _make_key(pl, cat)
    if key not in idx:  # регистронезависимый ключ — как в delete
        key = next((k for k in idx if k.lower() == key.lower()), key)
    old_fname = idx[key]["file"] if key in idx else None

    fname = f"{pl}_{_slug(cat)}.xlsx"
    owner = next((k for k, m in idx.items() if m["file"] == fname), None)
    if owner and owner != key:
        fname = f"{pl}_{_slug(cat)}_{abs(hash(key)) % 10000}.xlsx"

    try:
        (TEMPLATES_DIR / fname).write_bytes(data)
    except OSError as e:
        logger.error("Запись эталона %s в %s не удалась: %s", fname, TEMPLATES_DIR, e)
        raise _storage_unavailable(e) from e
    meta = {
        "platform": pl,
        "category_name": cat,
        "file": fname,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "uploaded_by": uploaded_by,
        "columns": _count_columns(data),
        "content_hash": content_hash,
    }
    idx[key] = meta
    _save_index(idx)  # атомарно (tmp + os.replace)

    if old_fname and old_fname != fname:
        try:
            (TEMPLATES_DIR / old_fname).unlink(missing_ok=True)
        except OSError as e:
            logger.warning("Старый файл эталона %s не удалён: %s", old_fname, e)
    logger.info(
        f"💾 Эталон [{pl}] ЗАМЕНЁН: '{cat}' → {fname} "
        f"(колонок: {meta['columns']}, загрузил: {uploaded_by})"
    )
    return meta


def delete_official_template(category_name: str, platform: str = "ozon") -> bool:
    idx = _load_index()
    key = _make_key(platform, category_name)
    meta = idx.pop(key, None)
    if not meta:
        for k in list(idx.keys()):
            if k.lower() == key.lower():
                meta = idx.pop(k)
                break
    _save_index(idx)
    if meta and (TEMPLATES_DIR / meta["file"]).exists():
        try:
            (TEMPLATES_DIR / meta["file"]).unlink()
        except OSError as e:
            logger.error("Удаление эталона %s не удалось: %s", meta["file"], e)
            raise _storage_unavailable(e) from e
        return True
    return False


def validate_template_bytes(data: bytes, platform: str = "ozon") -> str | None:
    """Проверяет, что загруженный файл является корректным XLSX-шаблоном площадки.

    R58: сначала контейнер — assert_safe_zip отсеивает zip-бомбы ДО
    попытки распаковки openpyxl (бэклог аудита R56 §4.5).
    """
    try:
        wb = open_safe_workbook(data, read_only=True)
    except UnsafeZipError as e:
        return f"Файл не прошёл проверку контейнера: {e}"
    except Exception as e:
        return f"Файл не читается как XLSX: {e}"
    try:
        ws = _find_data_sheet(wb)
        header_row = _find_header_row(ws)
        if header_row is None:
            return (
                "В файле не найдена строка заголовков (ожидается колонка «Артикул», "
                "«Ваш SKU *», «Код товара продавца», «Модель (seller SPU ID)*» или «Наименование»)"
            )
        return None
    finally:
        wb.close()
