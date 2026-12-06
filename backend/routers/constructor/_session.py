"""Анонимная сессия конструктора: POST /session, GET /session/{token},
PUT /session/{token}/cards, POST /validate (Коммит 16).

Модель — публичный превью-контур (Коммит 2): Redis-сессия с TTL 24 ч,
не более 3 карточек, автосейв карточек с продлением TTL активностью.
Точный суточный лимит новых сессий (5/IP) считается вручную в сервисе
(services/constructor.check_session_rate_limit) — не через slowapi:
нужны код RATE_LIMITED в конверте ошибки и заголовок Retry-After.

Ответы — no-store и без Set-Cookie: аноним не должен получать куку
сессии приложения (приватность как у превью).
"""

import asyncio
import logging

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from core.rate_limit import get_client_ip, limiter
from database.session import get_async_db
from services import funnel
from services.constructor import (
    MAX_CARDS_PER_REQUEST,
    check_session_rate_limit,
    create_session,
    load_session_or_410,
    sanitize_card_payload,
    save_cards,
    session_limits,
    validate_cards,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


class SessionCardsRequest(BaseModel):
    """Autosave: список карточек сессии (частично заполненные — норма)."""

    cards: list[dict] = Field(min_length=0, max_length=MAX_CARDS_PER_REQUEST)


class StartSessionRequest(BaseModel):
    """Коммит 16.1: utm-метки с SEO-страницы — в props constructor_session_start.

    Приходит с ?target={platform}&utm_source=seo&utm_campaign=konstruktor-{platform}
    (страницы /konstruktor-kartochki-*). Пустое тело — прежнее поведение.
    """

    utm_source: str = Field(default="", max_length=64)
    utm_campaign: str = Field(default="", max_length=128)


class ValidateCardsRequest(BaseModel):
    """Публичная валидация карточек (сессии или черновика) перед экспортом."""

    platform: str = Field(min_length=1, max_length=40)
    cards: list[dict] = Field(min_length=1, max_length=MAX_CARDS_PER_REQUEST)


@limiter.limit("10/minute")
@router.post("/session", status_code=201)
async def start_session(
    request: Request,
    response: Response,
    body: StartSessionRequest | None = None,
):
    """Новая анонимная сессия: token + пустой список карточек.

    Лимит 5 сессий/сутки с одного IP — точный счётчик Redis в сервисе
    (каждая попытка считается, 429 + Retry-After); slowapi 10/мин —
    внешний рубеж против молотилки.

    Тело (опционально, Коммит 16.1): {utm_source, utm_campaign} с SEO-страницы
    — прокидываются в props события constructor_session_start, чтобы в
    админке воронки было видно, какая площадка приводит сборки.
    """
    _no_store(response)
    ip = get_client_ip(request)
    check_session_rate_limit(ip)  # 429 RATE_LIMITED + Retry-After
    session = create_session(ip)
    funnel.emit(
        "constructor_session_start",
        request=request,
        props={"utm_source": body.utm_source, "utm_campaign": body.utm_campaign}
        if body
        else None,
    )
    return session


@limiter.limit("60/minute")
@router.get("/session/{token}")
async def get_session(request: Request, response: Response, token: str):
    """Карточки сессии повторно (resume после перезагрузки страницы)."""
    _no_store(response)
    session = load_session_or_410(token)  # 410 SESSION_EXPIRED
    return {"token": token, "cards": session.get("cards") or [], "limits": session_limits()}


@limiter.limit("30/minute")
@router.put("/session/{token}/cards")
async def put_cards(
    request: Request,
    response: Response,
    token: str,
    body: SessionCardsRequest,
):
    """Autosave карточек сессии (≤3, каждая — санитайз полей, TTL продлевается)."""
    _no_store(response)
    result = await asyncio.to_thread(save_cards, token, body.cards)
    funnel.emit(
        "constructor_autosave",
        token=token,
        request=request,
        props={"cards": len(body.cards)},
    )
    return result


@limiter.limit("30/minute")
@router.post("/validate")
async def validate(
    request: Request,
    response: Response,
    body: ValidateCardsRequest,
    db: AsyncSession = Depends(get_async_db),
):
    """Валидация карточек перед экспортом (те же правила, что у выгрузки).

    Карточки приходят инлайн (анонимная сессия их хранит у себя) и
    проходят санитайз с partial=True: черновик может быть недозаполнен,
    ошибки покажет валидация — так же, как у авторизованных карточек.
    """
    _no_store(response)
    cards = [sanitize_card_payload(c, partial=True) for c in body.cards]
    result = await validate_cards(db, cards, body.platform)
    funnel.emit(
        "constructor_validate",
        request=request,
        props={"platform": body.platform, "total": result["total"], "ready": result["ready"]},
    )
    return result
