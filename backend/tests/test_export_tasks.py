"""Тесты tasks/export_tasks.py — generate_xlsx_export_task без покрытия.

Проверяются: файл пишется как {task_id}_{filename} в каталог экспортов,
в результате — user_id (IDOR-fallback В-2), списание квоты ПОСЛЕ успешной
генерации, ленивая чистка запускается, constructor_export эмитится ровно
один раз с атрибутцией user_id (Коммит 16.1) и НЕ эмитится для обычных
товаров, ошибка генерации не списывает квоту и не эмитит событие; R59 —
повторная доставка того же task_id при живом lease завершается no-op
(без генерации, списания квоты и события воронки); R60 — повторная
доставка с протухшим lease перехватывает зависший running, завершает
его и эмитит событие ровно один раз, опоздавший finish отклонён.

Генератор и файловая система подменяются: юнит-контур не гоняет openpyxl.
"""

from pathlib import Path

import pytest

import tasks.export_tasks as export_tasks


class _Recording:
    def __init__(self):
        self.calls = []


@pytest.fixture(autouse=True)
def _export_jobs_table():
    """R59/R60: задача пишет реестр export_jobs (CAS pending→running→done).

    Юнит-контур не создаёт схему БД (см. tests/conftest.py), поэтому
    таблицу реестра создаём здесь; после теста чистим, чтобы остатки
    джоб не влияли на соседние прогоны. drop+create, а не create(checkfirst):
    персистентный файл юнит-БД может хранить таблицу прошлой схемы
    (до attempt/lease_expires_at) — пересоздание самовосстанавливает.
    """
    from database.models import ExportJob
    from database.session import SessionLocal, engine

    ExportJob.__table__.drop(bind=engine, checkfirst=True)
    ExportJob.__table__.create(bind=engine)
    yield
    with SessionLocal() as db:
        db.query(ExportJob).delete()
        db.commit()


@pytest.fixture
def no_progress_state(monkeypatch):
    """update_state пишет PROGRESS в celery result backend (Redis) — в юнит-
    окружении его нет; статусы здесь не предмет проверки."""
    monkeypatch.setattr(
        export_tasks.generate_xlsx_export_task, "update_state", lambda *a, **kw: None
    )


@pytest.fixture
def exports_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(export_tasks, "EXPORTS_DIR", Path(tmp_path))
    return Path(tmp_path)


@pytest.fixture
def no_cleanup(monkeypatch):
    """Чистка реального /app/media/exports в тестах запрещена."""
    monkeypatch.setattr(export_tasks, "_cleanup_old_exports", lambda *a, **kw: 0)


@pytest.fixture
def fake_generator(monkeypatch):
    rec = _Recording()

    def gen(products, specs_by_category, platform, user_id=None):
        rec.calls.append(
            {
                "products": products,
                "specs": specs_by_category,
                "platform": platform,
                # R58: задача передаёт владельца в генератор (личные шаблоны)
                "user_id": user_id,
            }
        )
        return b"XLSX-BYTES", "export-ozon.xlsx"

    monkeypatch.setattr(export_tasks, "generate_export", gen)
    return rec


@pytest.fixture
def fake_quota(monkeypatch):
    rec = _Recording()

    def consume(user_id, platform, products):
        rec.calls.append({"user_id": user_id, "platform": platform, "n": len(products)})

    import services.export_quota as quota_mod

    monkeypatch.setattr(quota_mod, "consume_quota", consume)
    return rec


@pytest.fixture
def funnel_events(monkeypatch):
    """Перехват funnel.emit: события воронки в БД не пишем."""
    events = []

    import services.funnel as funnel_mod

    monkeypatch.setattr(
        funnel_mod,
        "emit",
        lambda event, **kw: events.append({"event": event, **kw}),
    )
    return events


PRODUCTS = [{"id": 1, "name": "Товар", "constructor": {"session": "s1"}}]


def _run_task(**kwargs):
    # noqa: C901 — фикстуры инжектятся через тесты, здесь только вызов
    return export_tasks.generate_xlsx_export_task.apply(
        args=(kwargs.get("products", PRODUCTS), {}, "ozon", 42),
        kwargs={"constructor_cards": kwargs.get("constructor_cards", 0)},
        throw=True,
    ).get()


def test_task_writes_file_and_returns_metadata(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state
):
    res = _run_task()

    assert res["status"] == "completed"
    assert res["filename"] == "export-ozon.xlsx"
    assert res["total"] == 1
    assert res["percent"] == 100
    assert res["user_id"] == 42  # IDOR-fallback (В-2)

    files = list(exports_dir.iterdir())
    assert len(files) == 1
    # Path().name — кросс-платформенно: на Windows str(file_path) содержит
    # обратные слэши, split('/') не отрезал каталог и startswith падал
    assert files[0].name.startswith(Path(res["file_path"]).name.split("_")[0])
    assert files[0].read_bytes() == b"XLSX-BYTES"


def test_quota_consumed_once_after_success(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state
):
    _run_task()
    assert fake_quota.calls == [{"user_id": 42, "platform": "ozon", "n": 1}]


def test_constructor_export_emitted_once_with_user(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state, funnel_events
):
    """Коммит 16.1: карточки конструктора → constructor_export ровно один
    раз, с атрибцией user_id (раньше async-события теряли владельца)."""
    _run_task(constructor_cards=2)

    ctor_events = [e for e in funnel_events if e["event"] == "constructor_export"]
    assert len(ctor_events) == 1
    assert ctor_events[0]["user_id"] == 42
    assert ctor_events[0]["props"] == {"platform": "ozon", "cards": 2, "credits": 0}


def test_no_event_for_regular_products(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state, funnel_events
):
    """Обычные (не-конструкторские) выгрузки событие не создают."""
    _run_task(constructor_cards=0)
    assert funnel_events == []


def test_generation_failure_no_quota_no_event(
    exports_dir, fake_quota, no_cleanup, funnel_events, no_progress_state, monkeypatch
):
    """Ошибка генерации: квота не списана, событие не эмитится, задача падает."""

    def boom(products, specs, platform, user_id=None):
        raise RuntimeError("openpyxl exploded")

    monkeypatch.setattr(export_tasks, "generate_export", boom)

    with pytest.raises(RuntimeError, match="openpyxl exploded"):
        export_tasks.generate_xlsx_export_task.apply(
            args=(PRODUCTS, {}, "ozon", 42), throw=True
        ).get()

    assert fake_quota.calls == []
    assert funnel_events == []
    assert list(exports_dir.iterdir()) == []


def test_lazy_cleanup_runs_on_success(
    exports_dir, fake_generator, fake_quota, monkeypatch, no_progress_state
):
    """R30 (С-7): каждая завершённая выгрузка подметает просроченные файлы."""
    cleaned = {"n": 0}
    monkeypatch.setattr(
        export_tasks, "_cleanup_old_exports", lambda *a, **kw: cleaned.update(n=cleaned["n"] + 1)
    )
    _run_task()
    assert cleaned["n"] == 1


# ==================== R59: идемпотентность redelivery ====================


def test_job_status_transitions_pending_running_done(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state
):
    """Джоба: pending (create) → running (claim, attempt 1) → done (finish)."""
    from services import export_jobs

    export_jobs.create_job("job-ok-1", 42, "ozon")
    assert export_jobs.get_job_status("job-ok-1") == "pending"

    assert export_jobs.claim_job("job-ok-1", 42, "ozon") == 1
    assert export_jobs.get_job_status("job-ok-1") == "running"

    assert export_jobs.finish_job("job-ok-1", export_jobs.STATUS_DONE, 1) is True
    assert export_jobs.get_job_status("job-ok-1") == "done"


def test_redelivery_same_task_id_is_noop(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state, funnel_events
):
    """R59 (N1 ревью 21.12): вторая доставка того же task_id при живом
    lease — no-op.

    Генератор не вызывается повторно, квота не списывается второй раз,
    событие воронки не эмитится повторно, файл не плодится (одно имя).
    """
    task_id = "redelivery-0001"
    first = export_tasks.generate_xlsx_export_task.apply(
        args=(PRODUCTS, {}, "ozon", 42),
        kwargs={"constructor_cards": 2},
        task_id=task_id,
        throw=True,
    ).get()
    assert first["status"] == "completed"

    gen_calls = len(fake_generator.calls)
    quota_calls = list(fake_quota.calls)
    events = list(funnel_events)
    files = sorted(p.name for p in exports_dir.iterdir())

    second = export_tasks.generate_xlsx_export_task.apply(
        args=(PRODUCTS, {}, "ozon", 42),
        kwargs={"constructor_cards": 2},
        task_id=task_id,
        throw=True,
    ).get()

    assert second["status"] == "skipped"
    # джоба уже done (терминальный) — повторная доставка «опоздала целиком»
    assert second["reason"] == "job_already_finished"
    assert second["job_status"] == "done"
    assert len(fake_generator.calls) == gen_calls
    assert fake_quota.calls == quota_calls
    assert funnel_events == events
    assert sorted(p.name for p in exports_dir.iterdir()) == files


def test_redelivery_reclaims_stale_lease_and_finishes(
    exports_dir, fake_generator, fake_quota, no_cleanup, no_progress_state, funnel_events
):
    """R60 (ТЗ 21.1): крах воркера после claim → lease протух → повторная
    доставка перехватывает зависший running и завершает его.

    Симуляция краха: первая доставка забрала джобу (claim) и «умерла»,
    не закрыв (finish не вызван). Время ушло за горизонт аренды, брокер
    доставил задачу снова — перехват (attempt 2), генерация, ровно ОДНО
    событие воронки, файл один, квота списана один раз. Опоздавший finish
    первого воркера отклонён.
    """
    from datetime import timedelta

    from core.time import utcnow
    from database.models import ExportJob
    from database.session import SessionLocal
    from services import export_jobs

    task_id = "reclaim-0001"
    export_jobs.create_job(task_id, 42, "ozon")
    stale_attempt = export_jobs.claim_job(task_id, 42, "ozon")  # воркер взял…
    assert stale_attempt == 1
    # …и умер: finish не был вызван, время прошло за горизонт аренды
    with SessionLocal() as db:
        db.get(ExportJob, task_id).lease_expires_at = utcnow() - timedelta(seconds=1)
        db.commit()

    res = export_tasks.generate_xlsx_export_task.apply(
        args=(PRODUCTS, {}, "ozon", 42),
        kwargs={"constructor_cards": 2},
        task_id=task_id,
        throw=True,
    ).get()

    assert res["status"] == "completed"
    assert export_jobs.get_job_status(task_id) == "done"
    assert len(fake_generator.calls) == 1  # генерация — один раз на task_id
    assert len(fake_quota.calls) == 1
    ctor_events = [e for e in funnel_events if e["event"] == "constructor_export"]
    assert len(ctor_events) == 1  # событие — ровно одно (выигранный finish)
    assert len(list(exports_dir.iterdir())) == 1

    # «Очнувшийся» первый воркер не закрывает джобу поверх перехвата
    assert export_jobs.finish_job(task_id, export_jobs.STATUS_DONE, stale_attempt) is False
    assert export_jobs.get_job_status(task_id) == "done"


def test_generation_failure_marks_job_failed(
    exports_dir, fake_quota, no_cleanup, no_progress_state, monkeypatch
):
    """Ошибка генерации закрывает джобу failed (повторная доставка не
    повторит побочные эффекты, а статус виден в реестре)."""
    from services import export_jobs

    def boom(products, specs, platform, user_id=None):
        raise RuntimeError("openpyxl exploded")

    monkeypatch.setattr(export_tasks, "generate_export", boom)

    with pytest.raises(RuntimeError, match="openpyxl exploded"):
        export_tasks.generate_xlsx_export_task.apply(
            args=(PRODUCTS, {}, "ozon", 42), task_id="job-fail-1", throw=True
        ).get()

    assert export_jobs.get_job_status("job-fail-1") == "failed"
