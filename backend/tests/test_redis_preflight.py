"""R61 (§26.7): fail-fast префлайт AUTH-расхождения Redis.

Инцидент 23.12: requirepass у сервера + пустой REDIS_PASSWORD у клиентов.
Юнит-тесты мокают redis.Redis.from_url — реальный сервер не нужен; за то,
КОМУ именно компоуз раздаёт пароль, отвечает гейт test_compose_redis_env.py.
"""

from unittest import mock

import pytest
import redis

from core.redis_preflight import ensure_redis_auth

# Тексты ошибок сервера из логов стенда 23.12 (word-for-word)
HELLO_NOAUTH = (
    "HELLO must be called with the client already authenticated, otherwise "
    "the HELLO <proto> AUTH <user> <pass> option can be used to authenticate "
    "the client and select the RESP protocol version at the same time"
)
AUTH_NO_REQUIREPASS = (
    "ERR Client sent AUTH, but no password is set. Did you mean AUTH <username> <password>?"
)


def _client(exc=None):
    client = mock.Mock()
    if exc is not None:
        client.ping.side_effect = exc
    return client


def test_hello_without_auth_is_fatal_with_remedy():
    """Инцидент 23.12: клиент без пароля → сервер с requirepass.

    Воркер/beat должны упасть на старте с рецептом лечения, а не молча
    крутить «Authentication required» (100 ретраев по 30 с).
    """
    err = redis.exceptions.AuthenticationError(HELLO_NOAUTH)
    with (
        mock.patch.object(redis.Redis, "from_url", return_value=_client(err)),
        pytest.raises(RuntimeError) as excinfo,
    ):
        ensure_redis_auth("redis://redis:6379/0", source="worker")
    msg = str(excinfo.value)
    assert "worker" in msg
    assert "docker compose up -d" in msg
    assert "restart" in msg  # «НЕ docker compose restart»


def test_auth_without_requirepass_is_fatal():
    """Обратное расхождение (R59): пароль у клиента, сервер без requirepass."""
    err = redis.exceptions.ResponseError(AUTH_NO_REQUIREPASS)
    with (
        mock.patch.object(redis.Redis, "from_url", return_value=_client(err)),
        pytest.raises(RuntimeError, match="requirepass|пароль|REDIS_PASSWORD"),
    ):
        ensure_redis_auth("redis://:secret@redis:6379/0")


def test_non_auth_response_error_is_not_fatal():
    """Экзотический ResponseError на PING не блокирует старт."""
    err = redis.exceptions.ResponseError("ERR unknown command 'PING'")
    with mock.patch.object(redis.Redis, "from_url", return_value=_client(err)):
        ensure_redis_auth("redis://redis:6379/0")  # не поднимает исключение


def test_unreachable_redis_is_not_fatal():
    """Транзиентная недоступность — только warning: celery ретраит сам."""
    err = redis.exceptions.ConnectionError(
        "Error 111 connecting to redis:6379. Connection refused."
    )
    with mock.patch.object(redis.Redis, "from_url", return_value=_client(err)):
        ensure_redis_auth("redis://redis:6379/0")


def test_timeout_is_not_fatal():
    err = redis.exceptions.TimeoutError("Timeout connecting to redis")
    with mock.patch.object(redis.Redis, "from_url", return_value=_client(err)):
        ensure_redis_auth("redis://redis:6379/0")


def test_ok_ping_passes():
    with mock.patch.object(redis.Redis, "from_url", return_value=_client()):
        ensure_redis_auth("redis://:pw@redis:6379/0", source="backend")
