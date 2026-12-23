"""R61 (§26.7): гейт компоуза — REDIS_PASSWORD явно у каждого клиента Redis.

Инцидент 23.12: пароль до redis-сервера доходил через интерполяцию
${REDIS_PASSWORD} компоуза (видит и .env, и shell), а до backend/celery —
только через env_file .env (видит ТОЛЬКО файл). Пароль, заданный в shell
(или .env, обновлённый без пересоздания контейнеров), включал на сервере
--requirepass, но до клиентов не доезжал: воркеры крутили
«Authentication required», а первый POST /api/migrate/<id> падал 500 —
«HELLO must be called with the client already authenticated».

Правило: каждый сервис с CELERY_BROKER_URL / CELERY_RESULT_BACKEND /
REDIS_URL обязан объявлять REDIS_PASSWORD в environment ЯВНО — тогда
источник пароля у сервера и клиентов один (интерполяция компоуза).
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.prod.yml")
REDIS_CLIENT_KEYS = {"CELERY_BROKER_URL", "CELERY_RESULT_BACKEND", "REDIS_URL"}


def _load(name: str) -> dict:
    return yaml.safe_load((REPO_ROOT / name).read_text(encoding="utf-8"))


def _env_map(service: dict) -> dict:
    """environment в единый dict: ключ → сырое значение (list- и dict-форма)."""
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return {str(k): v for k, v in env.items()}
    return {str(item).split("=", 1)[0]: item for item in env}


def test_every_redis_client_service_declares_redis_password():
    offenders = []
    for name in COMPOSE_FILES:
        services = _load(name).get("services") or {}
        for svc, cfg in services.items():
            env = _env_map(cfg)
            if REDIS_CLIENT_KEYS & env.keys() and "REDIS_PASSWORD" not in env:
                offenders.append(f"{name}:{svc}")
    assert not offenders, (
        "Сервисы-клиенты Redis без ЯВНОГО REDIS_PASSWORD в environment "
        f"(инцидент R61 §26.7 — env_file не видит shell-окружение): {offenders}. "
        "Добавьте REDIS_PASSWORD интерполяцией компоуза — как у сервиса redis."
    )


def test_redis_service_password_comes_from_interpolation():
    """redis берёт пароль интерполяцией — единый источник с клиентами."""
    for name in COMPOSE_FILES:
        env = _env_map(_load(name)["services"]["redis"])
        assert "REDIS_PASSWORD" in env, f"{name}: redis обязан принимать REDIS_PASSWORD"
        assert "${REDIS_PASSWORD" in str(env["REDIS_PASSWORD"]), (
            f"{name}: redis.REDIS_PASSWORD должен идти интерполяцией компоуза, "
            "а не только через env_file (R61 §26.7)"
        )
