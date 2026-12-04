"""Claim — перенос товаров превью в аккаунт: POST /api/public/preview/{token}/claim.

Авторизация обязательна (get_current_user). Персист — тот же, что у
файлового импорта (routers/import_router/_support.py → repo.bulk_import,
upsert по external_id/sku в рамках пользователя).

Идемпотентность и атомарность (ревью Коммита 2, M1/3.1): право на claim
захватывается Lua compare-and-set по pubprev:{token} (services/
public_preview.claim_cas). Один параллельный запрос побеждает и переносит
товары; второй ждёт claim_result в payload и возвращает ТОТ ЖЕ ответ
(байт-в-байт). Результат хранится в сессии, записи с KEEPTTL — TTL
сессии claim-ом не продлевается. Событие public_claim_ok пишется ровно
один раз — повторы/проигравшие пишут public_claim_repeat (метрика воронки
не раздувается).

Лимит 10/мин считается ПО ПОЛЬЗОВАТЕЛЮ (ревью M2/3.2, счётчик
pubprev:rl:claim:{user_id} в Redis): офис за одним NAT не съедает квоту
соседа. slowapi-декоратор ниже — внешний грубый рубеж против молотилки.
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response

from core.auth import get_current_user
from core.rate_limit import limiter
from database.models import User
from services import funnel
from services.public_preview import (
    check_claim_rate_limit,
    claim_cas,
    claim_products,
    ensure_enabled,
    release_claim,
    save_claim_result,
    wait_claim_result,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@limiter.limit("60/minute")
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

    # M2: точный ТЗ-лимит — на пользователя (429 RATE_LIMITED + Retry-After)
    check_claim_rate_limit(current_user.id)

    # M1: атомарный захват права (410 SESSION_EXPIRED, если сессии нет)
    won, session = claim_cas(token, current_user.id)

    if not won:
        # Claim уже сделан (повтор или параллельный победитель ещё пишет):
        # ждём/возвращаем сохранённый claim_result — тот же ответ байт-в-байт
        result = await asyncio.to_thread(wait_claim_result, token)
        funnel.emit(
            "public_claim_repeat",
            token=token,
            user=current_user,
            request=request,
            props={
                "idempotent": True,
                "created": result.get("products_created"),
                "updated": result.get("products_updated"),
            },
        )
        return result

    try:
        result = await asyncio.to_thread(claim_products, session, current_user.id)
    except Exception as e:
        # Откатываем claimed — следующий запрос сможет повторить перенос
        release_claim(token)
        funnel.emit(
            "public_claim_fail",
            token=token,
            user=current_user,
            request=request,
            props={"reason": getattr(e, "error_code", type(e).__name__)},
        )
        raise

    save_claim_result(token, result)  # KEEPTTL: TTL сессии не трогаем

    funnel.emit(
        "public_claim_ok",
        token=token,
        user=current_user,
        request=request,
        props={"created": result["products_created"], "updated": result["products_updated"]},
    )
    return result
