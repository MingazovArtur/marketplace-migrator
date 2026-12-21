"""R58 (бэклог аудита R56 §4.5): глобальные настройки надёжности Celery.

Аудит: task_acks_late был включён только у purge-тасок (0062); падение
воркера mid-flight теряло задачу навсегда. Теперь: at-least-once глобально
+ task_reject_on_worker_lost (SIGKILL — тоже requeue) + prefetch=1.
"""

from celery_app import celery_app


def test_acks_late_enabled_globally():
    assert celery_app.conf.task_acks_late is True


def test_reject_on_worker_lost_enabled():
    assert celery_app.conf.task_reject_on_worker_lost is True


def test_prefetch_multiplier_is_one():
    assert celery_app.conf.worker_prefetch_multiplier == 1


def test_beat_retention_entries_present():
    """Регрессия 0062: расписание чисток не потерялось при правках conf."""
    schedule = celery_app.conf.beat_schedule
    assert "purge-kaspi-ops" in schedule
    assert "purge-waitlist" in schedule


def test_broker_password_injection():
    """celery_app читает env напрямую; при заданном REDIS_PASSWORD пароль
    попадает в broker/result URL (гейт прода требует пароль, см. config)."""
    import importlib
    import os
    from unittest.mock import patch

    import celery_app as mod

    with patch.dict(
        os.environ,
        {
            "CELERY_BROKER_URL": "redis://redis:6379/0",
            "CELERY_RESULT_BACKEND": "redis://redis:6379/1",
            "REDIS_PASSWORD": "e2e-pass",
        },
    ):
        reloaded = importlib.reload(mod)
        try:
            assert reloaded.broker_url == "redis://:e2e-pass@redis:6379/0"
            assert reloaded.result_backend == "redis://:e2e-pass@redis:6379/1"
        finally:
            importlib.reload(mod)  # вернуть прежнее состояние сессии
