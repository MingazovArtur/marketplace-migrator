"""
Эталонные шаблоны площадок (мультиплатформенные): загрузка/листинг/мета/
статус/скачивание/удаление.

Вынесено из монолита routers/export.py (Р1).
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


@router.post("/export/ozon-template/upload")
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
    совпало; обновление эталона = удалить + загрузить заново.
    """
    pl = (platform or "ozon").lower().strip()
    _guard_uploadable(pl)
    cat = await normalize_category_name(db, category_name, pl)

    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(
            status_code=400, detail="Нужен файл .xlsx — шаблон из кабинета площадки"
        )

    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл больше 15 МБ")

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
                "Удалите его или выберите другое название."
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


@router.get("/export/ozon-template/list")
async def list_official_templates(
    platform: str = Query("ozon"),
    current_user: User = Depends(get_current_user),
):
    return {"templates": template_filler.list_template_names(platform=platform)}


@router.get("/export/ozon-template/meta")
async def list_official_templates_meta(current_user: User = Depends(get_current_user)):
    # Аудит R51-7: uploaded_by раскрывал логин админа всем пользователям
    # (цель для брутфорса) — из пользовательских ответов поле убрано
    # (внутреннее хранилище и логи его сохраняют)
    templates = [
        {k: v for k, v in t.items() if k != "uploaded_by"}
        for t in template_filler.list_official_templates()
    ]
    return {"templates": templates}


@router.get("/export/ozon-template/status")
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


@router.get("/export/ozon-template/download")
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


@router.delete("/export/ozon-template")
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


@router.post("/export/my-templates/upload")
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

    if not file.filename or not file.filename.lower().endswith(".xlsx"):
        raise HTTPException(
            status_code=400, detail="Нужен файл .xlsx — шаблон из кабинета площадки"
        )

    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Файл больше 15 МБ")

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
                "Удалите его или выберите другое название."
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


@router.get("/export/my-templates/list")
async def list_my_templates(current_user: User = Depends(get_current_user)):
    """Листинг собственных шаблонов (scope = один пользователь)."""
    return {"templates": template_filler.list_user_templates(current_user.id)}


@router.get("/export/my-templates/status")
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


@router.get("/export/my-templates/download")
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


@router.delete("/export/my-templates")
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
