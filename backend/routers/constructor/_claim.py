"""Claim — перенос карточек анонимной сессии в аккаунт (Коммит 16):
POST /api/constructor/session/{token}/claim.

Авторизация обязательна (get_current_user). Механика — идемпотентный
атомарный claim по образцу превью (Коммит 5, ревью M1/M2):

  - право на перенос захватывается Lua compare-and-set по
    pubconstr:{token}: один параллельный запрос побеждает, второй ждёт
    claim_result и получает ТОТ ЖЕ ответ;
  - повторный claim не дублирует товары — external_id
    constructor:{token}:{ключ карточки} уникален;
  - лимит 10/мин — ПО ПОЛЬЗОВАТЕЛЮ (офис за NAT не съедает квоту
    соседа), slowapi-декоратор — внешний грубый рубеж.

Письмо/пароль не участвуют: карточки становятся товарами
source='manual', status='draft' — дальше пользовательский контур
(«Товары», валидация, экспорт).
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response

from core.auth import get_current_user
from core.rate_limit import limiter
from database.models import User
from services import funnel
from services.constructor import (
    check_claim_rate_limit,
    claim_cards,
    claim_cas,
    release_claim,
    save_claim_result,
    wait_claim_result,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@limiter.limit("60/minute")
@router.post("/session/{token}/claim")
async def claim(
    request: Request,
    response: Response,
    token: str,
    current_user: User = Depends(get_current_user),
):
    """Забрать карточки анонимной сессии в свой аккаунт (после регистрации)."""
    response.headers["Cache-Control"] = "no-store"

    # Точный лимит ТЗ — на пользователя (429 RATE_LIMITED + Retry-After)
    check_claim_rate_limit(current_user.id)

    # Атомарный захват права (410 SESSION_EXPIRED, если сессии нет)
    won, session = claim_cas(token, current_user.id)

    if not won:
        # Claim уже сделан (повтор или параллельный победитель ещё пишет):
        # ждём/возвращаем сохранённый claim_result — тот же ответ
        result = await asyncio.to_thread(wait_claim_result, token)
        funnel.emit(
            "constructor_claim_repeat",
            token=token,
            user=current_user,
            request=request,
            props={"created": result.get("cards_created")},
        )
        return result

    try:
        result = await asyncio.to_thread(claim_cards, session, current_user.id, token)
    except Exception as e:
        # Откатываем claimed — следующий запрос сможет повторить перенос
        release_claim(token)
        funnel.emit(
            "constructor_claim_fail",
            token=token,
            user=current_user,
            request=request,
            props={"reason": getattr(e, "error_code", type(e).__name__)},
        )
        raise

    save_claim_result(token, result)  # KEEPTTL: TTL сессии не трогаем

    funnel.emit(
        "constructor_claim_ok",
        token=token,
        user=current_user,
        request=request,
        props={"created": result["cards_created"], "skipped": result["cards_skipped"]},
    )
    return result
