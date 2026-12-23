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
    # Коммит 14: ретеншн Uzum — ledger 180 дн. + телеметрия 90 дн.
    assert "purge-uzum-ops" in schedule
    assert "purge-uzum-observations" in schedule


def test_uzum_queue_and_routes():
    """Коммит 14: очередь uzum_api объявлена, write-задача маршрутизируется
    в неё, ретеншн-чистки — в default (как kaspi-чистки)."""
    queues = {q.name for q in celery_app.conf.task_queues}
    assert "uzum_api" in queues
    routes = celery_app.conf.task_routes
    assert routes["tasks.uzum_write_commit_task"]["queue"] == "uzum_api"
    assert routes["tasks.purge_uzum_ops"]["queue"] == "default"
    assert routes["tasks.purge_uzum_observations"]["queue"] == "default"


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


def test_celery_env_rewrite_overrides_conf_properties():
    """R62 (§26.8): env переписан на инъектированный URL — celery-свойства
    с env-приоритетом (Settings.broker_url, conf.result_backend) обязаны
    видеть пароль, иначе consumer-пулы kombu остаются без AUTH.

    Инцидент 23.12 (после R61): префлайт зелёный (пингует broker_url из
    модуля), а consumer/mingle/gossip строят подключения по
    app.conf.broker_url — свойству, которое читает os.environ
    ПЕРВЫМ (celery/app/utils.py), молча переопределяя Celery(broker=...).
    Симптом: «Cannot connect ... Authentication required» при зелёном
    префлайте. Проверяем через САМИ свойства celery — регрессия на
    любую будущую смену приоритетов в celery/kombu.
    """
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
            # 1) env переписан на URL с паролем
            assert os.environ["CELERY_BROKER_URL"] == "redis://:e2e-pass@redis:6379/0"
            assert os.environ["CELERY_RESULT_BACKEND"] == "redis://:e2e-pass@redis:6379/1"
            # 2) celery-конфиг идёт через env-приоритетные свойства — и видит пароль
            assert reloaded.celery_app.conf.broker_url == "redis://:e2e-pass@redis:6379/0"
            assert reloaded.celery_app.conf.result_backend == "redis://:e2e-pass@redis:6379/1"
            # 3) split read/write: если заданы — тоже инъекцируются
            with patch.dict(
                os.environ,
                {"CELERY_BROKER_READ_URL": "redis://redis:6379/2"},
            ):
                again = importlib.reload(mod)
                assert (
                    os.environ["CELERY_BROKER_READ_URL"]
                    == "redis://:e2e-pass@redis:6379/2"
                )
                assert again.celery_app is not None
        finally:
            importlib.reload(mod)  # вернуть прежнее состояние сессии


def test_env_rewrite_noop_without_password():
    """R62 (§26.8): без REDIS_PASSWORD перезапись env не нужна и не должна
    происходить (URL без пароля == исходному env — guard на равенство).
    Иначе юнит-тесты «загрязняли» бы окружение своими broker-URL.
    """
    import importlib
    import os
    from unittest.mock import patch

    import celery_app as mod

    marker = "redis://redis:6379/0"
    with patch.dict(
        os.environ,
        {"CELERY_BROKER_URL": marker, "CELERY_RESULT_BACKEND": marker, "REDIS_PASSWORD": ""},
    ):
        before = dict(os.environ)
        reloaded = importlib.reload(mod)
        try:
            assert reloaded.broker_url == marker  # инъекция не сработала
            assert os.environ["CELERY_BROKER_URL"] == marker  # и env не тронут
            assert os.environ["CELERY_RESULT_BACKEND"] == marker
            assert os.environ.keys() >= before.keys()
        finally:
            importlib.reload(mod)


def test_worker_and_beat_preflight_wired():
    """R61 (§26.7): worker_init/beat_init подключены к redis-preflight.

    Инцидент 23.12: расхождение пароля (requirepass у сервера, пустой
    REDIS_PASSWORD у воркеров) молча крутило «Authentication required»
    100×30 с. Теперь воркер/beat падают на старте с рецептом лечения.
    """
    from unittest import mock

    from celery.signals import beat_init, worker_init

    import celery_app as mod

    # Сигналы зарегистрированы (реальные процессы worker/beat)
    assert worker_init.has_listeners()
    assert beat_init.has_listeners()

    # И среди живых ресиверов — именно наш префлайт
    names = set()
    for sig in (worker_init, beat_init):
        for receiver in sig._live_receivers(None):
            names.add(getattr(receiver, "__name__", str(receiver)))
    assert "_preflight_redis_auth" in names

    # Обработчик пингует broker URL (пароль уже инъектирован)
    with mock.patch.object(mod, "ensure_redis_auth") as preflight:
        mod._preflight_redis_auth(signal="worker_init")
    preflight.assert_called_once_with(mod.broker_url, source="celery")
