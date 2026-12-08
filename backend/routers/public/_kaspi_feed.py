"""Публичный авто-feed Kaspi: GET /api/public/kaspi-feed/{token}.xml (Коммит 13).

Анонимный эндпоинт для планировщика Kaspi (автозагрузка каждые 60 минут,
гайд §5.2): токен в URL — подписанная ссылка, sha256 хранится в
kaspi_feed_tokens. Никаких кук/CSRF (Kaspi — анонимный fetcher);
Cache-Control: no-store — файл собирается под запрос.

Гарантия полного каталога: снапшот отсутствует или старше 24 ч →
409 KASPI_FEED_STALE + алерт владельцу; частичный файл не отдаём НИКОГДА.
Rate-limit щедрый (Kaspi ходит раз в час, но его ретраи не должны 429-ить
каталог).
"""

import logging
import re

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from core.rate_limit import limiter
from database.session import get_async_db
from services import kaspi_feed

logger = logging.getLogger(__name__)
router = APIRouter()

# token.urlsafe(24): A-Za-z0-9_- (без точки — «.xml» отрезаем)
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
XML_MIME = "application/xml; charset=utf-8"


@limiter.limit("30/minute")
@router.get("/kaspi-feed/{token_file}")
async def kaspi_feed_endpoint(
    request: Request,
    token_file: str,
    db: AsyncSession = Depends(get_async_db),
):
    response_headers = {"Cache-Control": "no-store"}
    token = token_file[:-4] if token_file.endswith(".xml") else token_file
    if not _TOKEN_RE.match(token):
        # Мусорный/перебираемый токен = несуществующая ссылка (честный 404)
        return Response(status_code=404, headers=response_headers)

    feed_row = await _resolve(token)
    if feed_row is None:
        # Отозванный/неизвестный токен: не раскрываем разницу — 404
        return Response(status_code=404, headers=response_headers)

    xml = await kaspi_feed.build_feed(db, feed_row)
    return Response(content=xml, media_type=XML_MIME, headers=response_headers)


async def _resolve(token: str):
    import asyncio

    return await asyncio.to_thread(kaspi_feed.resolve_feed_token, token)
