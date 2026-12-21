"""Единый Redis-клиент приложения (Коммит 2 «Публичный превью-контур»).

До этого клиент создавали независимо несколько модулей (core/rate_limit.py,
services/cache_service.py, specs_monitor, demo_data) — каждый `redis.from_url`
это ОТДЕЛЬНЫЙ пул соединений к тому же Redis. Для нового публичного контура
нужен был ещё один клиент (сессии превью pubprev:*) — вместо четвёртого пула
клиент вынесен сюда и переиспользуется.

Модуль только создаёт клиент и НЕ пингует при импорте: в dev/тестах Redis
может отсутствовать — недоступность обрабатывают потребители (бан-чеки
fail-open, публичные роуты — 503, см. services/public_preview.py).
"""

import logging

import redis

from core.config import settings

logger = logging.getLogger(__name__)

# decode_responses=True: значения читаются строками (JSON сессий, счётчики) —
# тот же флаг, что у клиентов в core/rate_limit.py и services/cache_service.py
redis_client = redis.from_url(settings.redis_url_with_auth, decode_responses=True)


def get_redis() -> redis.Redis:
    """Точка доступа к общему клиенту (для DI/тестов)."""
    return redis_client
