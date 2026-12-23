"""R61 (§26.7): fail-fast проверка расхождения пароля Redis: сервер vs клиенты.

Инцидент 23.12 (логи стенда): redis поднят с --requirepass, но REDIS_PASSWORD
не дошёл до контейнеров backend/celery — env_file .env не видит shell-окружение,
а интерполяция компоуза видит. Симптомы молчаливые и отложенные:

  * воркеры: kombu крутит «Cannot connect ... Authentication required»
    (100 ретраев по 30 с) — очереди просто не работают;
  * backend: первый же POST /api/migrate/<id> отдаёт 500 ПОСЛЕ 20 ретраев
    result-backend'а — «HELLO must be called with the client already
    authenticated» + «Retry limit exceeded ... must be restarted».

Проверка — один PING по ФИНАЛЬНОМУ URL клиента (с уже инъектированным
паролем, как у реального клиента):

  * AuthenticationError / ResponseError про AUTH — конфигурация НЕ
    самовосстановится никогда: RuntimeError с рецептом лечения (fail-fast
    в духе ensure_production_security, R50/R58);
  * ConnectionError / TimeoutError — транзиентно (redis стартует,
    перезапускается): только предупреждение, ретраить умеет сам celery.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Рецепт один на все точки вызова (backend main.py, worker_init/beat_init)
_REMEDY = (
    "Сервер и клиенты разошлись по паролю Redis (requirepass у сервера "
    "включён/выключен, а REDIS_PASSWORD у клиента ему не соответствует — "
    "см. §26.7). Проверьте REDIS_PASSWORD в .env (или в shell) и "
    "пересоздайте стек: docker compose up -d. НЕ `docker compose restart` — "
    "restart переменные окружения не перечитывает."
)

# Подстроки ответов сервера, означающих именно AUTH-расхождение (а не
# произвольную ошибку протокола): fatal-ветка только для них.
_AUTH_MARKERS = ("auth", "password", "hello", "requirepass", "noauth", "wrongpass")


def _is_auth_error(exc: BaseException) -> bool:
    """AuthenticationError — да; ResponseError — только если текст про AUTH."""
    text = str(exc).lower()
    return any(marker in text for marker in _AUTH_MARKERS)


def ensure_redis_auth(url: str, *, timeout: float = 3.0, source: str = "redis") -> None:
    """PING по итоговому URL клиента; фатально — только расхождение AUTH.

    Вызывается из main.py (HTTP-приложение, до приёма трафика) и из
    celery_app.py (сигналы worker_init/beat_init — в тестах не срабатывают).
    Транзиентная недоступность НЕ роняет процесс: зависит_on-healthcheck уже
    прогрел redis, а если он упал в момент старта — celery сам ретраит.
    """
    import redis as redis_lib

    client = redis_lib.Redis.from_url(url, socket_connect_timeout=timeout, socket_timeout=timeout)
    try:
        client.ping()
    except redis_lib.exceptions.AuthenticationError as exc:
        raise RuntimeError(f"[{source}] Redis отклонил подключение: {exc}. {_REMEDY}") from exc
    except redis_lib.exceptions.ResponseError as exc:
        # «ERR Client sent AUTH, but no password is set» и обратные случаи —
        # фатально; прочие ResponseError на PING — экзотика, не блокируем старт
        if _is_auth_error(exc):
            raise RuntimeError(f"[{source}] Redis отклонил подключение: {exc}. {_REMEDY}") from exc
        logger.warning("[%s] Redis PING вернул ошибку (%s) — продолжаем", source, exc)
    except (redis_lib.exceptions.ConnectionError, redis_lib.exceptions.TimeoutError) as exc:
        logger.warning(
            "[%s] Redis недоступен на старте (%s) — продолжаем: celery будет ретраить",
            source,
            exc,
        )
    else:
        logger.info("[%s] Redis preflight: AUTH/соединение проверены (R61)", source)
