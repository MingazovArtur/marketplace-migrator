"""Личные шаблоны пользователей (R58): «самим загружать шаблоны».

Зеркалит хранилище общих эталонов (_storage.py), но скоуп — ОДИН
пользователь: каталог users/{user_id}/ со своим index.json. Личные
шаблоны видит, качает и удаляет только владелец; на экспорт владельца
личный шаблон влияет ПРИОРИТЕТНЕЕ общего эталона, на остальных — никак.

Почему отдельный index.json на пользователя, а не общий: чтение-правка
index.json — не атомарная операция; общий файл стирал бы чужие записи
при одновременных загрузках двух пользователей. Внутри одного
пользователя конкурентные загрузки — его собственная забота.

Импорты из _storage — ТОЛЬКО ленивые (внутри функций): _storage
импортирует этот модуль на верхнем уровне (user_id-резолюция для
экспорта), верхнего цикла быть не должно.
"""

import json
import logging
import os
from datetime import datetime
from pathlib import Path

from core.config import settings
from core.exceptions import AppException
from services.template_filler._common import UNIVERSAL_NAMES, _slug

logger = logging.getLogger(__name__)


def _root() -> Path:
    """Корень личного хранилища: $USER_TEMPLATES_DIR, иначе брат каталога
    эталонов (…/templates/users рядом с …/templates/ozon).

    Читается ПРИ ВЫЗОВЕ (не при импорте): тесты монкипатчат
    _storage.TEMPLATES_DIR после импорта пакета — личное хранилище
    обязано следовать за ним (tmp-изоляция тестов).
    """
    explicit = os.getenv("USER_TEMPLATES_DIR")
    if explicit:
        return Path(explicit)
    from services.template_filler import _storage

    return _storage.TEMPLATES_DIR.parent / "users"


def _dir_for(user_id: int) -> Path:
    """Каталог одного пользователя. int() — защита от неожидаемых типов
    в user_id (path traversal исключён по построению)."""
    return _root() / str(int(user_id))


def _index_path(user_id: int) -> Path:
    return _dir_for(user_id) / "index.json"


def _storage_unavailable(exc: OSError, user_id: int) -> AppException:
    """Симметрично _storage._storage_unavailable: root-owned volume после
    R29 — человекочитаемый 503, а не сырой PermissionError."""
    return AppException(
        message=(
            f"Каталог личных шаблонов недоступен для записи: {_dir_for(user_id)} "
            "(файлы принадлежат root). Перезапустите стек: docker compose up -d — "
            "стартовый сервис volumes_fix исправит права на volume. "
            "При ручном запуске: chown -R app:app <каталог>."
        ),
        status_code=503,
        error_code="TEMPLATE_STORAGE_UNAVAILABLE",
        details={"dir": str(_dir_for(user_id)), "errno": exc.errno},
    )


def _key(platform: str, category_name: str) -> str:
    """Формат ключа СИНХРОНЕН с _storage._make_key (проверяется тестом
    test_user_templates.py::test_key_format_synced_with_admin_store)."""
    return f"{(platform or 'ozon').lower().strip()}::{(category_name or '').strip()}"


def _load_index(user_id: int) -> dict[str, dict]:
    p = _index_path(user_id)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for k, val in (raw or {}).items():
        if isinstance(val, dict) and val.get("file"):
            pl = (val.get("platform") or "ozon").lower().strip()
            cat = (val.get("category_name") or k.split("::", 1)[-1] or "").strip()
            out[_key(pl, cat)] = {
                "platform": pl,
                "category_name": cat,
                "file": val.get("file"),
                "uploaded_at": val.get("uploaded_at"),
                "columns": val.get("columns"),
                "content_hash": val.get("content_hash"),
            }
    return out


def _save_index(user_id: int, index: dict[str, dict]) -> None:
    """Атомарная запись индекса (R60/N3): tmp-файл + os.replace.

    Прямая write_text на живом index.json рвала бы его при падении
    посередине (частичная запись) и оставляла без индекса ВСЁ личное
    хранилище пользователя. os.replace атомарен на POSIX и Windows."""
    try:
        _dir_for(user_id).mkdir(parents=True, exist_ok=True)
        tmp = _index_path(user_id).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, _index_path(user_id))
    except OSError as e:
        logger.error("Запись личного индекса (user=%s) не удалась: %s", user_id, e)
        raise _storage_unavailable(e, user_id) from e


def _count_columns(data: bytes) -> int | None:
    """Переиспользуем админский подсчёт (ленивый импорт — без цикла)."""
    from services.template_filler._storage import _count_columns as _admin_count

    return _admin_count(data)


# ==================== Резолюция (зеркало админской цепочки) ====================


def _resolve_user_meta(user_id: int, category_name: str | None, platform: str) -> dict | None:
    """
    1. Точное совпадение (platform, category_name).
    2. Совпадение по конечному типу категории («Одежда / Футболки» -> «Футболки»).
    3. Универсальный шаблон пользователя («Универсальный», «Общий», «Все категории»).
    4. Фолбэк: первый доступный личный шаблон этой площадки.
    """
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip()
    idx = _load_index(user_id)

    mine: list[dict] = []
    for meta in idx.values():
        if meta.get("platform") == pl and (_dir_for(user_id) / meta["file"]).exists():
            mine.append(meta)
    if not mine:
        return None

    if cat:
        for m in mine:
            if m["category_name"].lower() == cat.lower():
                return m
        cat_leaf = cat.split("/")[-1].strip().lower()
        for m in mine:
            m_leaf = m["category_name"].split("/")[-1].strip().lower()
            if cat_leaf and m_leaf == cat_leaf:
                return m

    for m in mine:
        if m["category_name"].strip().lower() in UNIVERSAL_NAMES:
            return m

    return mine[0]


# ==================== Публичный API личного хранилища ====================


def has_user_template(user_id: int, category_name: str = "", platform: str = "ozon") -> bool:
    return _resolve_user_meta(user_id, category_name, platform) is not None


def user_template_path(
    user_id: int, category_name: str = "", platform: str = "ozon"
) -> Path | None:
    meta = _resolve_user_meta(user_id, category_name, platform)
    if not meta:
        return None
    p = _dir_for(user_id) / meta["file"]
    return p if p.exists() else None


def get_user_template_meta(
    user_id: int, category_name: str = "", platform: str = "ozon"
) -> dict | None:
    return _resolve_user_meta(user_id, category_name, platform)


def list_user_templates(user_id: int) -> list[dict]:
    """Метаданные личных шаблонов одного пользователя (scope изолирован)."""
    idx = _load_index(user_id)
    res = []
    for meta in idx.values():
        if (_dir_for(user_id) / meta["file"]).exists():
            res.append(meta)
    return sorted(res, key=lambda x: (x.get("platform") or "ozon", x.get("category_name") or ""))


# ==================== R59 (M1): квота личных шаблонов ====================


def template_usage(user_id: int, exclude_key: str | None = None) -> dict:
    """Использование квоты: {count, bytes} по index.json + размерам файлов.

    Записи индекса без файла не учитываются — тот же критерий, что в
    list_user_templates: «мёртвая» запись (файл стёрт вручную) не должна
    съедать квоту и блокировать новые загрузки.

    exclude_key (R60/N3): ключ «platform::category» замещаемой записи —
    при replace старый файл будет перезаписан/удалён, его байты не
    занимают квоту вместе с новым файлом.
    """
    d = _dir_for(user_id)
    count = 0
    total = 0
    for k, meta in _load_index(user_id).items():
        if exclude_key and k == exclude_key:
            continue
        p = d / meta["file"]
        try:
            if p.exists():
                count += 1
                total += p.stat().st_size
        except OSError:
            continue
    return {"count": count, "bytes": total}


def assert_user_template_quota(
    user_id: int, incoming_bytes: int, exclude_key: str | None = None
) -> dict:
    """Квота личных шаблонов ДО записи файла (находка M1 ревью 21.12).

    Rate-limit 10/мин ограничивает скорость загрузок, но не накопление:
    без квоты аккаунт мог забить диск сотнями файлов по 15 МБ. Лимиты —
    settings.MAX_USER_TEMPLATES (шт.) и MAX_USER_TEMPLATES_BYTES (байты);
    проверка по index.json + фактическим размерам, превышение → 400
    TEMPLATE_QUOTA_EXCEEDED с деталями {count, bytes, limit}.

    exclude_key (R60/N3): замещаемая запись не считается — replace не
    должен требовать освободить квоту под то, что сам же и освободит.

    Возвращает снапшот использования (нужен логам/тестам).
    """
    usage = template_usage(user_id, exclude_key=exclude_key)
    count_limit = max(0, int(settings.MAX_USER_TEMPLATES))
    bytes_limit = max(0, int(settings.MAX_USER_TEMPLATES_BYTES))
    incoming = max(0, int(incoming_bytes))
    count_after = usage["count"] + 1
    bytes_after = usage["bytes"] + incoming

    if count_after > count_limit or bytes_after > bytes_limit:
        if count_after > count_limit:
            reason = f"по количеству: {usage['count']} из {count_limit} шаблонов уже загружено"
        else:
            reason = (
                f"по объёму: {usage['bytes']} из {bytes_limit} байт занято, "
                f"новый файл — {incoming} байт"
            )
        raise AppException(
            message=(
                f"Лимит личных шаблонов исчерпан ({reason}). "
                "Удалите старый шаблон и повторите загрузку."
            ),
            status_code=400,
            error_code="TEMPLATE_QUOTA_EXCEEDED",
            details={
                "count": usage["count"],
                "bytes": usage["bytes"],
                "incoming_bytes": incoming,
                "limit": {"count": count_limit, "bytes": bytes_limit},
            },
        )
    return usage


def read_user_template_bytes(
    user_id: int, category_name: str, platform: str = "ozon"
) -> bytes | None:
    idx = _load_index(user_id)
    exact = idx.get(_key(platform, category_name))
    if exact and (_dir_for(user_id) / exact["file"]).exists():
        return (_dir_for(user_id) / exact["file"]).read_bytes()
    p = user_template_path(user_id, category_name, platform=platform)
    return p.read_bytes() if p else None


def save_user_template(
    user_id: int,
    category_name: str,
    data: bytes,
    platform: str = "ozon",
    content_hash: str | None = None,
) -> dict:
    # R59 (M1): авторитетная проверка квоты — до записи файла. Роутер
    # проверяет раньше (fail-fast до дорогой канонизации дедупа), здесь —
    # последняя линия для любого другого вызывающего (тесты, будущие роуты).
    assert_user_template_quota(user_id, len(data))

    d = _dir_for(user_id)
    d.mkdir(parents=True, exist_ok=True)
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip() or "Универсальный (все категории)"

    idx = _load_index(user_id)
    k = _key(pl, cat)
    fname = f"{pl}_{_slug(cat)}.xlsx"

    # Коллизия имени файла с ДРУГИМ ключом (в рамках одного пользователя)
    owner = next((o for o, m in idx.items() if m["file"] == fname), None)
    if owner and owner != k:
        fname = f"{pl}_{_slug(cat)}_{abs(hash(k)) % 10000}.xlsx"

    try:
        (d / fname).write_bytes(data)
    except OSError as e:
        logger.error("Запись личного шаблона (user=%s) %s: %s", user_id, fname, e)
        raise _storage_unavailable(e, user_id) from e

    meta = {
        "platform": pl,
        "category_name": cat,
        "file": fname,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "columns": _count_columns(data),
        "content_hash": content_hash,
    }
    idx[k] = meta
    _save_index(user_id, idx)
    logger.info(
        f"👤 Личный шаблон [{pl}] сохранён: user={user_id} '{cat}' → {fname} "
        f"(колонок: {meta['columns']})"
    )
    return meta


def replace_user_template(
    user_id: int,
    category_name: str,
    data: bytes,
    platform: str = "ozon",
    content_hash: str | None = None,
) -> dict:
    """Атомарная замена существующего личного шаблона (R60/N3).

    Вызывающий уже проверил: запись существует, валидна структура,
    дедуп против других записей пройден, квота посчитана с исключением
    этой записи. Здесь — только файловая механика: новый файл пишется
    ДО смены индекса (каталог всегда консистентен «индекс ⊆ файлы»),
    индекс обновляется атомарно (tmp + os.replace), затем удаляется
    старый файл. Возвращает НОВЫЕ метаданные записи."""
    d = _dir_for(user_id)
    d.mkdir(parents=True, exist_ok=True)
    pl = (platform or "ozon").lower().strip()
    cat = (category_name or "").strip() or "Универсальный (все категории)"

    idx = _load_index(user_id)
    k = _key(pl, cat)
    if k not in idx:  # регистронезависимый ключ — как в delete
        k = next((kk for kk in idx if kk.lower() == k.lower()), k)
    old_fname = idx[k]["file"] if k in idx else None

    fname = f"{pl}_{_slug(cat)}.xlsx"
    owner = next((o for o, m in idx.items() if m["file"] == fname), None)
    if owner and owner != k:
        fname = f"{pl}_{_slug(cat)}_{abs(hash(k)) % 10000}.xlsx"

    try:
        (d / fname).write_bytes(data)
    except OSError as e:
        logger.error("Запись личного шаблона (user=%s) %s: %s", user_id, fname, e)
        raise _storage_unavailable(e, user_id) from e

    meta = {
        "platform": pl,
        "category_name": cat,
        "file": fname,
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "columns": _count_columns(data),
        "content_hash": content_hash,
    }
    idx[k] = meta
    _save_index(user_id, idx)  # атомарно (tmp + os.replace)

    # старый файл удаляем ПОСЛЕ индекса: сбой между ними оставит мёртвый
    # файл-орфан (квоту он не ест — не в индексе), но не битый индекс
    if old_fname and old_fname != fname:
        try:
            (d / old_fname).unlink(missing_ok=True)
        except OSError as e:
            logger.warning(
                "Старый файл личного шаблона (user=%s) %s не удалён: %s",
                user_id,
                old_fname,
                e,
            )
    logger.info(
        f"👤 Личный шаблон [{pl}] ЗАМЕНЁН: user={user_id} '{cat}' → {fname} "
        f"(колонок: {meta['columns']})"
    )
    return meta


def delete_user_template(user_id: int, category_name: str, platform: str = "ozon") -> bool:
    idx = _load_index(user_id)
    k = _key(platform, category_name)
    meta = idx.pop(k, None)
    if not meta:
        for kk in list(idx.keys()):
            if kk.lower() == k.lower():
                meta = idx.pop(kk)
                break
    _save_index(user_id, idx)
    if meta and (_dir_for(user_id) / meta["file"]).exists():
        try:
            (_dir_for(user_id) / meta["file"]).unlink()
        except OSError as e:
            logger.error("Удаление личного шаблона (user=%s) %s: %s", user_id, meta["file"], e)
            raise _storage_unavailable(e, user_id) from e
        return True
    return False


def get_user_template_exact(
    user_id: int, category_name: str, platform: str = "ozon"
) -> dict | None:
    """ТОЧНАЯ запись индекса по (platform, category), без резолюции-фолбэка.

    Для replace (R60/N3): заменять можно ровно ту запись, которую назвали,
    а не «универсальный, если точного нет». Ключ регистронезависим —
    как в delete_user_template."""
    idx = _load_index(user_id)
    k = _key(platform, category_name)
    if k in idx:
        return idx[k]
    for kk, meta in idx.items():
        if kk.lower() == k.lower():
            return meta
    return None


def read_user_template_file(user_id: int, file_name: str | None) -> bytes | None:
    """Прочитать личный файл по ИМЕНИ из метаданных (для дедупа).

    Дедуп по наполнению работает по записям индекса; имя файла — единственный
    ключ к байтам без прохождения резолюции (важно: резолюция подбирала бы
    ДРУГОЙ шаблон, а нужен именно тот, что в записи).
    """
    if not file_name:
        return None
    p = _dir_for(user_id) / file_name
    return p.read_bytes() if p.exists() else None
