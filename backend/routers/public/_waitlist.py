"""Лист ожидания платных паков: POST /api/public/waitlist (Дельта 11.3).

Выделенный консент-эндпоинт вместо PII в аналитике (находка M2 ревью
08.12): email с формы /pricing больше не ходит beacon-ом в
product_events.props — анонимная аналитика без consent/retention и
публичный эндпоинт допускали и хранение ПДн «по пути», и инъекцию чужих
адресов. Теперь подписка пишется в waitlist_signups (email + consent_at +
utm), в funnel уходит только {utm_campaign, email_hash}.

Порядок проверок: rate-limit (считает КАЖДУЮ попытку) → валидация email
→ consent → запись. Ответ дубля — 200 идемпотентно (строка и её consent_at
не трогаются), первой записи — 201; тело одинаковое {success: true} —
по статусу нельзя перечислить, кто уже подписан.
"""

import asyncio
import logging

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from core.exceptions import AppException
from core.rate_limit import get_client_ip
from services import funnel
from services.public_preview import ensure_enabled
from services.waitlist import check_waitlist_rate_limit, normalize_email, signup

logger = logging.getLogger(__name__)
router = APIRouter()


class WaitlistRequest(BaseModel):
    """Подписка на уведомление о платных паках: {email, consent, utm_campaign}.

    consent с default=False: отсутствие ключа = нет согласия = 400
    CONSENT_REQUIRED (а не 422 от pydantic — контракт ТЗ 11.3).
    """

    email: str = Field(max_length=254)
    consent: bool = False
    # Единственная метка, которую реально шлёт форма (data-campaign);
    # обобщённый utm-объект с whitelist-ключами — оверинжиниринг для
    # одного измерения, плоское поле валидируется тривиально
    utm_campaign: str | None = Field(default=None, max_length=128)


@router.post("/waitlist")
async def waitlist_signup(request: Request, response: Response, body: WaitlistRequest):
    """Consent-подписка в лист ожидания; дубль → 200 идемпотентно."""
    response.headers["Cache-Control"] = "no-store"
    ensure_enabled()  # 404 PUBLIC_DISABLED — контур выключен конфигурацией

    ip = get_client_ip(request)
    check_waitlist_rate_limit(ip)  # 429 RATE_LIMITED + Retry-After

    email = normalize_email(body.email)  # 400 INVALID_EMAIL

    if not body.consent:
        raise AppException(
            message="Нужно согласие на обработку email — отметьте чекбокс на форме.",
            status_code=400,
            error_code="CONSENT_REQUIRED",
        )

    created = await asyncio.to_thread(signup, email, body.utm_campaign)

    # Воронка: только псевдонимы, без PII (props = {utm_campaign, email_hash}).
    # Эмит ТОЛЬКО на новую запись: дубль не считается новым спросом, метрика
    # pack_waitlist = уникальные консент-подписки.
    if created:
        props = {"email_hash": funnel.hash_email(email)}
        campaign = (body.utm_campaign or "").strip()[:128]
        if campaign:
            props["utm_campaign"] = campaign
        funnel.emit("pack_waitlist", request=request, props=props)

    # 201 — создана, 200 — дубль (тела одинаковые, перечисление подписчиков
    # по ответу невозможно)
    if created:
        response.status_code = 201
    return {"success": True}
