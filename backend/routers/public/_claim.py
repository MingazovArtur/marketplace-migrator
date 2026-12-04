"""Claim — перенос товаров превью в аккаунт: POST /api/public/preview/{token}/claim.

Авторизация обязательна (get_current_user). Идемпотентность — по флагу
claimed в сессии: повторный вызов возвращает ПРЕЖНИЙ результат, не пишет
товары второй раз. Персист — тот же, что у файлового импорта
(routers/import_router/_support.py → repo.bulk_import, upsert по
external_id/sku в рамках пользователя).
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response

from core.auth import get_current_user
from core.rate_limit import limiter
from database.models import User
from services import funnel
from services.public_preview import (
    claim_products,
    ensure_enabled,
    load_session_or_410,
    update_session,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@limiter.limit("10/minute")
@router.post("/preview/{token}/claim")
async def claim_preview(
    request: Request,
    response: Response,
    token: str,
    current_user: User = Depends(get_current_user),
):
    """Забрать товары превью в свой аккаунт (после регистрации).

    Кредиты не списываются (их нет); источник помечается public_demo —
    метка останется для будущего grandfathering.
    """
    ensure_enabled()
    response.headers["Cache-Control"] = "no-store"

    session = load_session_or_410(token)  # 410 SESSION_EXPIRED

    # Идемпотентность по флагу: claim уже сделан — прежний результат без записи
    if session.get("claimed"):
        funnel.emit(
            "public_claim_ok",
            token=token,
            user=current_user,
            request=request,
            props={"idempotent": True},
        )
        return session["claim_result"]

    try:
        result = await asyncio.to_thread(claim_products, session, current_user.id)
    except Exception as e:
        funnel.emit(
            "public_claim_fail",
            token=token,
            user=current_user,
            request=request,
            props={"reason": getattr(e, "error_code", type(e).__name__)},
        )
        raise

    session = {
        **session,
        "claimed": True,
        "claim_user_id": current_user.id,
        "claim_result": result,
    }
    update_session(token, session)

    funnel.emit(
        "public_claim_ok",
        token=token,
        user=current_user,
        request=request,
        props={"created": result["products_created"], "updated": result["products_updated"]},
    )
    return result
