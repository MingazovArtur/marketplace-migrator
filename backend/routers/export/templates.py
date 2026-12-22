"""
Шаблоны площадок (мультиплатформенные): загрузка/листинг/мета/статус/
скачивание/удаление/замена — общие эталоны (админ) и личные (пользователи).

Вынесено из монолита routers/export.py (Р1).

R60 (N2 review 21.12): канонические пути — /api/templates/official/* и
/api/templates/personal/*. Прежние /api/export/ozon-template/* и
/api/export/my-templates/* остаются legacy-алиасами (те же хендлеры,
заголовки Deprecation/Sunset — middleware в main.py, в OpenAPI помечены
deprecated); удаляются после ALIAS_SUNSET_HTTP_DATE (+90 дней).

R60 (N3 review 21.12): явный replace — PUT /api/templates/personal/
{platform}/{category} и PUT /api/templates/official/{platform}/{category}
с form-флагом confirm_replace=true: валидация структуры + bomb-guard +
дедуп против ДРУГИХ записей (content-дубль → 409 по-прежнему), квота
пересчитана (замещаемая запись не считается), старый файл удалён, index
обновлён атомарно (tmp + os.replace). Без флага — прежний 409 «на имя»:
молчаливая перезапись чужого/своего эталона запрещена. {id} из ТЗ =
естественный ключ хранилища (platform, category) — числовых id в
файловом сторе нет; категория идёт path-конвертером (:path), т.к. имена
содержат « / ». Версионирование не вводим (docs §26.5).
"""

import logging

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from core.auth import get_current_admin_user, get_current_user
from core.platforms import Platform
from core.rate_limit import limiter
from database.models import User
from database.session import get_async_db
from routers.export._queries import normalize_category_name
from routers.export._support import XLSX_MIME, safe_disposition
from services import template_filler
from services.template_filler._dedup import name_key
from services.template_filler._storage import TEMPLATES_DIR

logger = logging.getLogger(__name__)
router = APIRouter()

# R58: площадки, для которых имеет смысл загружать СВОЙ XLSX-шаблон.
# Uzum исключён: экспорт идёт через встроенный официальный .xlsm с VBA
# (xlsx_generator/uzum.py), шаблон пользователя (.xlsx, без макросов) там
# применяться не может.
UPLOADABLE_PLATFORMS = tuple(p for p in Platform.all_values() if p != "uzum")

# Лимит на загрузки шаблонов: операция тяжёлая (zip-чек + канонизация
# наполнения всей книги), 10/мин на аккаунт достаточно с запасом.
TEMPLATE_UPLOAD_RATE = "10/minute"

# R60 (N2): дата выключения legacy-алиасов /api/export/ozon-template/* и
# /api/export/my-templates/* — +90 дней с публикации канона (2026-12-22).
# После этой даты алиасы удаляются, канон /api/templates/* — единственный.
ALIAS_SUNSET_HTTP_DATE = "Mon, 22 Mar 2027 00:00:00 GMT"
ALIAS_PATH_PREFIXES = ("/api/export/ozon-template", "/api/export/my-templates")


def _guard_uploadable(platform: str) -> None:
    pl = (platform or "").lower().strip()
    if pl == "uzum":
        raise HTTPException(
            status_code=400,
            detail=(
                "Uzum использует встроенный официальный .xlsm-шаблон с макросами — "
                "загрузка своего шаблона для этой площадки не требуется."
            ),
        )
    if pl not in UPLOADABLE_PLATFORMS:
        raise HTTPException(
            status_code=400, detail=f"Платформа «{pl or '?'}» не поддерживает загрузку шаблонов"
        )


def _read_upload(file: UploadFile) -> bytes:
    """Общие проверки файла замены/загрузки: .xlsx и потолок 15 МБ."""
    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(
            status_code=400, detail="Нужен файл .xlsx — шаблон из кабинета площадки"
        )
    data = file.file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл больше 15 МБ")
    return data


def _other_entries(entries: list[dict], platform: str, category_name: str) -> list[dict]:
    """Записи того же scope БЕЗ замещаемой — дедуп replace идёт только
    «против других» (R60/N3): свой же файл под своим именем менять можно."""
    pl = (platform or "ozon").lower().strip()
    nk = name_key(category_name or "")
    return [
        m
        for m in entries
        if not (
            (m.get("platform") or "ozon").lower().strip() == pl
            and name_key(m.get("category_name") or "") == nk
        )
    ]


def _dup_409(dup: dict, *, lane: str) -> None:
    """Единые ответы дедупа (R58 → сохранены в replace, R60/N3)."""
    if dup["reason"] == "content":
        raise HTTPException(
            status_code=409,
            detail=(
                f"Такой файл уже загружен {lane} «{dup['existing_name']}» — "
                "наполнение совпадает. Удалите старую запись или загрузите другой файл."
            ),
        )
    raise HTTPException(
        status_code=409,
        detail=f"Имя «{dup['existing_name']}» занято другой записью с иным наполнением.",
    )


@router.post("/templates/official/upload")
@limiter.limit(TEMPLATE_UPLOAD_RATE)
async def upload_official_template(
    request: Request,
    category_name: str = Form("Универсальный (все категории)"),
    platform: str = Form("ozon"),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Приём эталонного XLSX-шаблона для любой площадки (Ozon, Яндекс Маркет, WB, Магнит).

    Только для администраторов (было В-2 код-ревью): эталон влияет на
    экспорт ВСЕХ пользователей — перезаписывать его рядовым пользователям нельзя.

    R58: дедупликация — по наполнению (SHA-256 канонических значений ячеек)
    и по названию (casefold + пробелы). Дубликат → 409 с указанием, что
    совпало; обновление эталона — PUT /api/templates/official/{platform}/
    {category} с confirm_replace=true (R60/N3) или удалить + загрузить.
    """
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)

    data = _read_upload(file)

    problem = template_filler.validate_template_bytes(data, platform=pl)
    if problem:
        raise HTTPException(status_code=400, detail=f"Это не валидный шаблон {pl}: {problem}")

    fingerprint = template_filler.content_fingerprint(data)
    dup = template_filler.find_duplicate(
        template_filler.list_official_templates(),
        pl,
        cat,
        fingerprint,
        reader=lambda m: (TEMPLATES_DIR / m["file"]).read_bytes(),
    )
    if dup:
        if dup["reason"] == "content":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Такой файл уже загружен как эталон «{dup['existing_name']}» [{pl}] "
                    "— наполнение совпадает. Удалите старый эталон или загрузите другой файл."
                ),
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Эталон «{cat}» [{pl}] уже существует с другим наполнением. "
                "Замените его через PUT /api/templates/official/"
                f"{pl}/{cat} с confirm_replace=true или удалите."
            ),
        )

    meta = template_filler.save_official_template(
        cat, data, uploaded_by=current_user.username, platform=pl, content_hash=fingerprint
    )
    return {
        "ok": True,
        "platform": pl,
        "category": cat,
        "size": len(data),
        "columns": meta.get("columns"),
        "message": f"Эталон [{pl}] для «{cat}» сохранён ({meta.get('columns')} колонок).",
    }


@router.get("/templates/official/list")
async def list_official_templates(
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
):
    return {"templates": template_filler.list_template_names(platform=platform)}


@router.get("/templates/official/meta")
async def list_official_templates_meta(current_user: User = Depends(get_current_user)):
    # Аудит R51-7: uploaded_by раскрывал логин админа всем пользователям
    # (цель для брутфорса) — из пользовательских ответов поле убрано
    # (внутреннее хранилище и логи его сохраняют)
    templates = [
        {k: v for k, v in t.items() if k != "uploaded_by"}
        for t in template_filler.list_official_templates()
    ]
    return {"templates": templates}


@router.get("/templates/official/status")
async def ozon_template_status(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    pl = (platform or "ozon").lower().strip()
    cat = await normalize_category_name(db, category_name, pl)
    meta = template_filler.get_template_meta(cat, platform=pl)
    # Аудит R51-7: uploaded_by — внутреннее поле, наружу не отдаём
    if isinstance(meta, dict):
        meta = {k: v for k, v in meta.items() if k != "uploaded_by"}
    return {
        "platform": pl,
        "category": cat,
        "has_official_template": meta is not None,
        "meta": meta,
    }


@router.get("/templates/official/download")
async def download_official_template(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    pl = (platform or "ozon").lower().strip()
    cat = await normalize_category_name(db, category_name, pl)
    data = template_filler.read_template_bytes(cat, platform=pl)
    if not data:
        raise HTTPException(status_code=404, detail=f"Эталон для «{cat}» [{pl}] не найден")
    fname = f"{pl}_{cat.replace('/', '_').strip()}.xlsx"
    return Response(
        content=data,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": safe_disposition(fname)},
    )


@router.delete("/templates/official")
async def delete_official_template(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Удаление эталона — только админ (было В-2 код-ревью: мог любой пользователь)."""
    pl = (platform or "ozon").lower().strip()
    cat = await normalize_category_name(db, category_name, pl)
    deleted = template_filler.delete_official_template(cat, platform=pl)
    if not deleted:
        raise HTTPException(status_code=404, detail="Эталон не найден")
    logger.info(f"🗑 Эталон [{pl}] удалён: '{cat}' (пользователь {current_user.username})")
    return {"ok": True, "platform": pl, "category": cat}


@router.put("/templates/official/{platform}/{category:path}")
@limiter.limit(TEMPLATE_UPLOAD_RATE)
async def replace_official_template(
    request: Request,
    platform: str,
    category: str,
    file: UploadFile = File(...),
    confirm_replace: bool = Form(False),
    current_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Явная замена общег эталона (R60/N3, ТЗ 21.2).

    Только админ (эталон влияет на экспорт всех пользователей). Заменять
    можно ТОЛЬКО существующую запись (404 иначе); без confirm_replace —
    прежний 409 «на имя» (защита от молчаливой перезаписи). Валидация
    структуры + bomb-guard + дедуп против ДРУГИХ эталонов (content-дубль
    → 409), квоты у админ-полосы нет. Старый файл удаляется, index
    обновляется атомарно (tmp + os.replace). Версионирование не вводим
    (docs §26.5) — история изменений эталонов не нужна, git-модель
    версионирования здесь избыточна.
    """
    pl = (platform or "").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category, pl)

    existing = template_filler.get_official_template_exact(cat, platform=pl)
    if not existing:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Эталон «{cat}» [{pl}] не найден — замещать нечего. "
                "Загрузите новый через POST /api/templates/official/upload."
            ),
        )
    if not confirm_replace:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Эталон «{cat}» [{pl}] уже существует. Для замены передайте "
                "confirm_replace=true — молчаливая перезапись эталона, влияющего "
                "на экспорт всех пользователей, запрещена."
            ),
        )

    data = _read_upload(file)

    problem = template_filler.validate_template_bytes(data, platform=pl)
    if problem:
        raise HTTPException(status_code=400, detail=f"Это не валидный шаблон {pl}: {problem}")

    fingerprint = template_filler.content_fingerprint(data)
    dup = template_filler.find_duplicate(
        _other_entries(template_filler.list_official_templates(), pl, cat),
        pl,
        cat,
        fingerprint,
        reader=lambda m: (TEMPLATES_DIR / m["file"]).read_bytes(),
    )
    if dup:
        _dup_409(dup, lane="как эталон")

    meta = template_filler.replace_official_template(
        cat, data, uploaded_by=current_user.username, platform=pl, content_hash=fingerprint
    )
    logger.info(
        f"💾 Эталон [{pl}] «{cat}» ЗАМЕНЁН админом {current_user.username} "
        f"(hash: {fingerprint[:12]}…)"
    )
    return {
        "ok": True,
        "replaced": True,
        "platform": pl,
        "category": cat,
        "size": len(data),
        "columns": meta.get("columns"),
        "message": f"Эталон [{pl}] для «{cat}» заменён ({meta.get('columns')} колонок).",
    }


# ==================== R58: личные шаблоны пользователей ====================
#
# «Самим загружать шаблоны»: каждый пользователь может загрузить скачанный
# из кабинета площадки XLSX-шаблон в ЛИЧНОЕ хранилище (users/{id}/). Личный
# шаблон приоритетнее общего эталона ТОЛЬКО для экспорта владельца;
# другие пользователи его не видят (scope изолирован и на листинге, и на
# файловом уровне — дедуп внутри своих шаблонов, к общим эталонам проверки
# не касаются).


def _my_reader(user_id: int):
    """reader для find_duplicate: как прочитать личный файл по метаданным."""
    from services.template_filler import _user_store

    def read(meta: dict):
        return _user_store.read_user_template_file(user_id, meta.get("file"))

    return read


@router.post("/templates/personal/upload")
@limiter.limit(TEMPLATE_UPLOAD_RATE)
async def upload_my_template(
    request: Request,
    category_name: str = Form("Универсальный (все категории)"),
    platform: str = Form("ozon"),
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """
    Загрузка личного шаблона (доступна любому вошедшему пользователю).

    Дедуп — в пределах собственных шаблонов пользователя, по той же схеме,
    что и у общих эталонов: по наполнению и по названию (409 с пояснением).
    """
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)

    data = _read_upload(file)

    # R59 (M1 ревью 21.12): квота личных шаблонов — ДО записи файла и до
    # дорогой канонизации наполнения (дедуп читает все свои файлы): аккаунт
    # на пределе не должен тратить CPU на заведомо отклоняемую загрузку.
    template_filler.assert_user_template_quota(current_user.id, len(data))

    problem = template_filler.validate_template_bytes(data, platform=pl)
    if problem:
        raise HTTPException(status_code=400, detail=f"Это не валидный шаблон {pl}: {problem}")

    fingerprint = template_filler.content_fingerprint(data)
    dup = template_filler.find_duplicate(
        template_filler.list_user_templates(current_user.id),
        pl,
        cat,
        fingerprint,
        reader=_my_reader(current_user.id),
    )
    if dup:
        if dup["reason"] == "content":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"У вас уже загружен этот файл — как личный шаблон "
                    f"«{dup['existing_name']}» [{pl}]. Наполнение совпадает; "
                    "удалите старый или загрузите другой файл."
                ),
            )
        raise HTTPException(
            status_code=409,
            detail=(
                f"Личный шаблон «{cat}» [{pl}] уже существует с другим наполнением. "
                "Замените его через PUT /api/templates/personal/"
                f"{pl}/{cat} с confirm_replace=true или удалите."
            ),
        )

    meta = template_filler.save_user_template(
        current_user.id, cat, data, platform=pl, content_hash=fingerprint
    )
    return {
        "ok": True,
        "platform": pl,
        "category": cat,
        "size": len(data),
        "columns": meta.get("columns"),
        "message": (
            f"Личный шаблон [{pl}] для «{cat}» сохранён ({meta.get('columns')} колонок). "
            "При выгрузке он приоритетнее общего эталона."
        ),
    }


@router.get("/templates/personal/list")
async def list_my_templates(current_user: User = Depends(get_current_user)):
    """Листинг собственных шаблонов (scope = один пользователь)."""
    return {"templates": template_filler.list_user_templates(current_user.id)}


@router.get("/templates/personal/status")
async def my_template_status(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Какой шаблон сработает при выгрузке: личный → общий эталон.

    Поле source: personal | global | null. personal/global — метаданные
    каждого слоя по отдельности (uploaded_by не раскрываем, R51-7).
    """
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)

    personal = template_filler.get_user_template_meta(current_user.id, cat, platform=pl)
    global_meta = template_filler.get_template_meta(cat, platform=pl)
    effective = personal or global_meta

    def _strip(m):
        return {k: v for k, v in (m or {}).items() if k != "uploaded_by"} if m else None

    return {
        "platform": pl,
        "category": cat,
        "personal": _strip(personal),
        "global": _strip(global_meta),
        "source": "personal" if personal else ("global" if global_meta else None),
        "effective": _strip(effective),
    }


@router.get("/templates/personal/download")
async def download_my_template(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)
    data = template_filler.read_user_template_bytes(current_user.id, cat, platform=pl)
    if not data:
        raise HTTPException(status_code=404, detail=f"Личный шаблон для «{cat}» [{pl}] не найден")
    fname = f"my_{pl}_{cat.replace('/', '_').strip()}.xlsx"
    return Response(
        content=data,
        media_type=XLSX_MIME,
        headers={"Content-Disposition": safe_disposition(fname)},
    )


@router.delete("/templates/personal")
async def delete_my_template(
    category_name: str = "Универсальный (все категории)",
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Удаление — только своего шаблона (scope изолирован по user_id)."""
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)
    deleted = template_filler.delete_user_template(current_user.id, cat, platform=pl)
    if not deleted:
        raise HTTPException(status_code=404, detail="Личный шаблон не найден")
    logger.info(f"🗑 Личный шаблон [{pl}] удалён: '{cat}' (user {current_user.id})")
    return {"ok": True, "platform": pl, "category": cat}


@router.put("/templates/personal/{platform}/{category:path}")
@limiter.limit(TEMPLATE_UPLOAD_RATE)
async def replace_my_template(
    request: Request,
    platform: str,
    category: str,
    file: UploadFile = File(...),
    confirm_replace: bool = Form(False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Явная замена СВОЕГО личного шаблона (R60/N3, ТЗ 21.2).

    Scope — только владелец (чужой (platform, category) для этого
    пользователя просто не существует → 404). Без confirm_replace —
    прежний 409 «на имя». Валидация + bomb-guard + дедуп против других
    СВОИХ записей (content-дубль → 409), квота пересчитана с исключением
    замещаемой записи (replace не требует освободить место под себя).
    Старый файл удалён, index обновлён атомарно. Версионирование не
    вводим (docs §26.5).
    """
    pl = (platform or "").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category, pl)

    existing = template_filler.get_user_template_exact(current_user.id, cat, platform=pl)
    if not existing:
        raise HTTPException(
            status_code=404,
            detail=(
                f"Личный шаблон «{cat}» [{pl}] не найден — замещать нечего. "
                "Загрузите новый через POST /api/templates/personal/upload."
            ),
        )
    if not confirm_replace:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Личный шаблон «{cat}» [{pl}] уже существует. Для замены "
                "передайте confirm_replace=true (или удалите шаблон и загрузите заново)."
            ),
        )

    data = _read_upload(file)

    # Квота с исключением замещаемой записи: старые байты освободятся
    # этим же запросом — двойной счёт запрещён (R60/N3)
    exclude = f"{existing.get('platform', pl)}::{existing.get('category_name', cat)}"
    template_filler.assert_user_template_quota(current_user.id, len(data), exclude_key=exclude)

    problem = template_filler.validate_template_bytes(data, platform=pl)
    if problem:
        raise HTTPException(status_code=400, detail=f"Это не валидный шаблон {pl}: {problem}")

    fingerprint = template_filler.content_fingerprint(data)
    dup = template_filler.find_duplicate(
        _other_entries(template_filler.list_user_templates(current_user.id), pl, cat),
        pl,
        cat,
        fingerprint,
        reader=_my_reader(current_user.id),
    )
    if dup:
        _dup_409(dup, lane="у вас как личный шаблон")

    meta = template_filler.replace_user_template(
        current_user.id, cat, data, platform=pl, content_hash=fingerprint
    )
    return {
        "ok": True,
        "replaced": True,
        "platform": pl,
        "category": cat,
        "size": len(data),
        "columns": meta.get("columns"),
        "message": (
            f"Личный шаблон [{pl}] для «{cat}» заменён ({meta.get('columns')} колонок). "
            "При выгрузке он приоритетнее общего эталона."
        ),
    }


# ==================== R60 (N2): legacy-алиасы со Sunset ====================
#
# Канонические пути — /api/templates/{official,personal}/* (выше). Прежние
# /api/export/ozon-template/* и /api/export/my-templates/* остаются
# алиасами: ТЕ ЖЕ хендлеры, зарегистрированные повторно. Заголовки
# Deprecation/Sunset на все ответы алиасов (включая ошибки и прямые
# Response — download) проставляет middleware в main.py: per-route
# dependency не покрывает ответ, возвращённый эндпоинтом напрямую.
# В OpenAPI алиасы помечены deprecated=True. Удаление — после
# ALIAS_SUNSET_HTTP_DATE; фронтенд уже переключён на канон.

alias_router = APIRouter()

_LEGACY_ROUTES = (
    ("/export/ozon-template/upload", upload_official_template, ["POST"]),
    ("/export/ozon-template/list", list_official_templates, ["GET"]),
    ("/export/ozon-template/meta", list_official_templates_meta, ["GET"]),
    ("/export/ozon-template/status", ozon_template_status, ["GET"]),
    ("/export/ozon-template/download", download_official_template, ["GET"]),
    ("/export/ozon-template", delete_official_template, ["DELETE"]),
    ("/export/my-templates/upload", upload_my_template, ["POST"]),
    ("/export/my-templates/list", list_my_templates, ["GET"]),
    ("/export/my-templates/status", my_template_status, ["GET"]),
    ("/export/my-templates/download", download_my_template, ["GET"]),
    ("/export/my-templates", delete_my_template, ["DELETE"]),
)

for _path, _endpoint, _methods in _LEGACY_ROUTES:
    alias_router.add_api_route(
        _path,
        _endpoint,
        methods=_methods,
        deprecated=True,
        name=f"legacy_{_endpoint.__name__}",
    )
