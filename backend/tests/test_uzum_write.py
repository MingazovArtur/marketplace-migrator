"""Юнит-тесты Uzum write-контура (Коммит 14): guards, ledger, lease/CAS,
квота-заглушка, rollback-реверс, идемпотентность, dry-run без write.

Стенд: sqlite unit-БД (таблицы uzum_* пересоздаются), FakeRedis для
локов/кэшей, клиент подменён стабами данных каталога (никакой сети).
"""

from datetime import timedelta

import pytest

from core.config import settings
from core.exceptions import AppException
from core.time import utcnow
from database.models import UzumCredential, UzumJob, UzumWriteOp
from database.session import SessionLocal
from services import uzum_api_client as api
from services import uzum_credentials, uzum_jobs, uzum_write
from services.export_quota import QuotaExceededError

# Каталог магазина для стабов (schema-derived, fixtures/uzum)
SHOPS = [{"id": 101, "name": "Магазин"}]
SKU_INDEX = [
    {
        "sku_id": 90001,
        "product_id": 5001,
        "sku_title": "Футболка / M",
        "product_title": "Футболка oversize",
        "price": 100000,
        "barcode": 4780123456789,
    },
    {
        "sku_id": 90002,
        "product_id": 5001,
        "sku_title": "Футболка / L",
        "product_title": "Футболка oversize",
        "price": 100000,
        "barcode": 4780123456796,
    },
    {
        "sku_id": 90003,
        "product_id": 5002,
        "sku_title": "Кружка",
        "product_title": "Кружка",
        "price": 30000,
        "barcode": 4780999888777,
    },
]
STOCKS = [
    {"sku_id": 90001, "barcode": "4780123456789", "amount": 8},
    {"sku_id": 90002, "barcode": "4780123456796", "amount": 5},
    {"sku_id": 90003, "barcode": "4780999888777", "amount": 0},
]


@pytest.fixture(autouse=True, scope="module")
def _tables():
    from database.models import ProductEvent
    from database.session import engine

    for model in (UzumJob, UzumWriteOp, UzumCredential, ProductEvent):
        model.__table__.drop(engine, checkfirst=True)
        model.__table__.create(engine, checkfirst=True)
    yield


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    """Контур включён, ключ есть, клиент работает по стабам каталога."""
    monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "UZUM_TOKEN_ENC_KEY", "", raising=False)
    monkeypatch.setattr(uzum_write.uzum_credentials, "get_active_token", lambda uid: "test-key")
    monkeypatch.setattr(api, "ensure_enabled", lambda: None)
    monkeypatch.setattr(api, "shops", lambda uid, token, **kw: SHOPS)
    monkeypatch.setattr(api, "sku_index", lambda uid, token, shop: SKU_INDEX)
    monkeypatch.setattr(api, "stocks_all", lambda uid, token, **kw: STOCKS)
    # локи/кэши — фейк Redis (set с nx)
    from tests.test_uzum_api_client import FakeRedis

    monkeypatch.setattr(uzum_write, "redis_client", FakeRedis())


@pytest.fixture(autouse=True)
def _no_task_dispatch(monkeypatch):
    """Очередь подменяется: apply_async записывает вызовы (без брокера)."""
    dispatched: list[tuple] = []

    class EagerTask:
        @staticmethod
        def apply_async(args, queue=None, **kw):
            dispatched.append((args, queue))

    import tasks as tasks_pkg

    monkeypatch.setattr(tasks_pkg, "uzum_write_commit_task", EagerTask)
    import services.uzum_write as uw

    monkeypatch.setattr(uw, "uzum_write_commit_task", EagerTask, raising=False)
    return dispatched


def _preview(user_id: int, ops: list[dict], shop_id: int = 101) -> dict:
    return uzum_write.preview(user_id, shop_id, ops)


def _commit(user_id: int, job_id: str, confirm=None, consent=True) -> dict:
    return uzum_write.commit(user_id, job_id, confirm or [], consent)


# ---------------------------------------------------------------------------
# Guards (чистая функция, ТЗ 14.4)
# ---------------------------------------------------------------------------


class TestGuards:
    def _sku(self, sku_id=90001):
        return next(s for s in SKU_INDEX if s["sku_id"] == sku_id)

    def test_price_out_of_bounds(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 0, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert [g["code"] for g in guards] == ["BAD_PRICE"]

    def test_price_above_max(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 999999001, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BAD_PRICE" in [g["code"] for g in guards]

    def test_price_non_int(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": "1000", "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BAD_PRICE" in [g["code"] for g in guards]

    def test_price_deviation_confirmable_per_item(self):
        """Отклонение >30% — подтверждаемый guard с confirm_id = code:index."""
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 200000, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        deviation = [g for g in guards if g["code"] == "PRICE_DEVIATION"]
        assert len(deviation) == 1
        assert deviation[0]["level"] == "confirmable"

    def test_price_small_change_no_guard(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 110000, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert guards == []

    def test_amount_negative(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "stock", "amount": -1, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BAD_AMOUNT" in [g["code"] for g in guards]

    def test_amount_over_int32(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "stock", "amount": 2147483648, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BAD_AMOUNT" in [g["code"] for g in guards]

    def test_barcode_missing(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "stock", "amount": 3, "sku_id": 90001},
            sku_row=self._sku(),
            barcode=None,
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BARCODE_MISSING" in [g["code"] for g in guards]

    def test_barcode_duplicate_in_batch(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "stock", "amount": 3, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={"4780123456789": 2},
            shop_barcodes={"4780123456789"},
        )
        assert "BARCODE_DUPLICATE" in [g["code"] for g in guards]

    def test_barcode_foreign(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "stock", "amount": 3, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4777000000000",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BARCODE_FOREIGN" in [g["code"] for g in guards]

    def test_sku_not_found(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 100, "sku_id": 999999},
            sku_row=None,
            barcode=None,
            barcode_counts={},
            shop_barcodes=set(),
        )
        assert [g["code"] for g in guards] == ["SKU_NOT_FOUND"]

    def test_sku_product_mismatch(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 100, "sku_id": 90001, "product_id": 7777},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "SKU_PRODUCT_MISMATCH" in [g["code"] for g in guards]

    def test_full_price_bounds_checked_too(self):
        guards = uzum_write.evaluate_op_guards(
            {"field": "price", "sell_price": 100, "full_price": 0, "sku_id": 90001},
            sku_row=self._sku(),
            barcode="4780123456789",
            barcode_counts={},
            shop_barcodes={"4780123456789"},
        )
        assert "BAD_PRICE" in [g["code"] for g in guards]


# ---------------------------------------------------------------------------
# Preview: дифф + ноль write-вызовов
# ---------------------------------------------------------------------------


class TestPreview:
    def test_diff_old_new_and_job_created(self):
        job = _preview(
            1,
            [
                {"field": "price", "sku_id": 90001, "sell_price": 110000},
                {"field": "stock", "sku_id": 90002, "amount": 20},
            ],
        )
        assert job["status"] == "preview"
        assert job["consent_required"] is True  # consent ещё не зафиксирован
        price_row = job["rows"][0]
        assert price_row["old_value"] == "100000"
        assert price_row["new_value"] == "110000"
        assert price_row["would"] == "apply"
        stock_row = job["rows"][1]
        assert stock_row["old_value"] == "5"
        assert stock_row["new_value"] == "20"
        assert stock_row["barcode"] == "4780123456796"  # разрешён из каталога

    def test_preview_zero_write_calls(self, monkeypatch):
        """Dry-run — НОЛЬ write-вызовов (инвариант ТЗ 14.6)."""

        def _no_write(*a, **kw):
            raise AssertionError("write-вызов при dry-run!")

        monkeypatch.setattr(api, "set_prices", _no_write)
        monkeypatch.setattr(api, "set_stocks", _no_write)
        _preview(1, [{"field": "price", "sku_id": 90001, "sell_price": 110000}])

    def test_shop_not_in_user_shops(self):
        with pytest.raises(AppException) as e:
            _preview(1, [{"field": "stock", "sku_id": 90001, "amount": 1}], shop_id=999)
        assert e.value.error_code == "UZUM_SHOP_NOT_FOUND"

    def test_token_missing_409(self, monkeypatch):
        monkeypatch.setattr(uzum_write.uzum_credentials, "get_active_token", lambda uid: None)
        with pytest.raises(AppException) as e:
            _preview(2, [{"field": "stock", "sku_id": 90001, "amount": 1}])
        assert e.value.status_code == 409
        assert e.value.error_code == "UZUM_TOKEN_MISSING"


# ---------------------------------------------------------------------------
# Commit: серверная валидация confirm + consent
# ---------------------------------------------------------------------------


class TestCommit:
    def test_consent_required(self):
        job = _preview(3, [{"field": "stock", "sku_id": 90001, "amount": 9}])
        with pytest.raises(AppException) as e:
            uzum_write.commit(3, job["job_id"], [], consent=False)
        assert e.value.error_code == "UZUM_WRITE_CONSENT_REQUIRED"
        assert "цены/остатки изменятся" in e.value.message

    def test_unconfirmed_deviation_409(self):
        job = _preview(3, [{"field": "price", "sku_id": 90001, "sell_price": 200000}])
        confirm_id = job["rows"][0]["guards"][0]["confirm_id"]
        assert confirm_id == "PRICE_DEVIATION:0"
        with pytest.raises(AppException) as e:
            _commit(3, job["job_id"], confirm=[])
        assert e.value.error_code == "UZUM_WRITE_GUARD"
        # с per-item подтверждением — проходит
        result = _commit(3, job["job_id"], confirm=[confirm_id])
        assert result["status"] == "queued"

    def test_blocked_ops_not_sent_but_audited(self, _no_task_dispatch):
        job = _preview(
            4,
            [
                {"field": "price", "sku_id": 90001, "sell_price": 0},  # BAD_PRICE
                {"field": "stock", "sku_id": 90002, "amount": 7},  # ок
            ],
        )
        result = _commit(4, job["job_id"])
        assert result["summary"]["blocked"] == 1
        assert result["summary"]["pending"] == 1
        with SessionLocal() as db:
            ops = db.query(UzumWriteOp).filter(UzumWriteOp.job_id == job["job_id"]).all()
            statuses = sorted(op.status for op in ops)
            assert statuses == ["blocked", "pending"]
            # блокнутая операция не дошла до очереди отправки — но в аудите есть
            blocked = next(op for op in ops if op.status == "blocked")
            assert "вне допустимых границ" in (blocked.error or "")  # guard BAD_PRICE

    def test_repeat_commit_rejected(self, _no_task_dispatch):
        job = _preview(5, [{"field": "stock", "sku_id": 90001, "amount": 9}])
        _commit(5, job["job_id"])
        with pytest.raises(AppException) as e:
            _commit(5, job["job_id"])
        assert e.value.error_code == "UZUM_WRITE_STATE"

    def test_idempotency_same_day_skipped(self, _no_task_dispatch):
        """Дубль-ключ (тот же sku/значение/день) → skipped БЕЗ вызова API."""
        ops = [{"field": "stock", "sku_id": 90001, "amount": 9}]
        job1 = _preview(6, ops)
        _commit(6, job1["job_id"])
        # тот же sku тем же значением в тот же день — новая джоба, операция skipped
        job2 = _preview(6, ops)
        result = _commit(6, job2["job_id"])
        assert result["summary"]["skipped"] == 1
        assert result["summary"]["pending"] == 0


# ---------------------------------------------------------------------------
# Lease/CAS (по образцу export_jobs, ТЗ 14.3)
# ---------------------------------------------------------------------------


class TestLease:
    def test_claim_queue_and_finish_by_attempt(self):
        job = _preview(7, [{"field": "stock", "sku_id": 90001, "amount": 1}])
        _commit(7, job["job_id"])
        attempt = uzum_jobs.claim_job(job["job_id"])
        assert attempt == 1
        assert uzum_jobs.finish_job(job["job_id"], "done", attempt) is True
        assert uzum_jobs.get_job(job["job_id"]).status == "done"

    def test_second_claim_while_lease_live_is_noop(self):
        job = _preview(7, [{"field": "stock", "sku_id": 90001, "amount": 2}])
        _commit(7, job["job_id"])
        assert uzum_jobs.claim_job(job["job_id"]) == 1
        assert uzum_jobs.claim_job(job["job_id"]) is None  # lease жив → no-op

    def test_stale_lease_reclaimed_by_redelivery(self):
        """Краш после claim → повторная доставка перехватывает протухший lease."""
        job = _preview(7, [{"field": "stock", "sku_id": 90001, "amount": 3}])
        _commit(7, job["job_id"])
        assert uzum_jobs.claim_job(job["job_id"]) == 1
        # воркер «умер»: искусственно протухляем lease
        with SessionLocal() as db:
            db.get(UzumJob, job["job_id"])  # noqa: B018
            db.query(UzumJob).filter(UzumJob.id == job["job_id"]).update(
                {"lease_expires_at": utcnow() - timedelta(seconds=1)}
            )
            db.commit()
        assert uzum_jobs.claim_job(job["job_id"]) == 2  # перехват
        # опоздавший первый воркер не закрывает джобу поверх перехвата
        assert uzum_jobs.finish_job(job["job_id"], "done", 1) is False
        assert uzum_jobs.finish_job(job["job_id"], "done", 2) is True

    def test_finish_validates_status(self):
        with pytest.raises(ValueError):
            uzum_jobs.finish_job("whatever", "preview", 1)


# ---------------------------------------------------------------------------
# Воркер: батчи, edit_denied, квота, откат
# ---------------------------------------------------------------------------


class TestWorker:
    def test_success_flow(self, monkeypatch, _no_task_dispatch):
        calls = []
        monkeypatch.setattr(
            api, "set_prices", lambda uid, t, shop, body: calls.append(("price", body))
        )
        monkeypatch.setattr(api, "set_stocks", lambda uid, t, body: calls.append(("stock", body)))
        job = _preview(
            8,
            [
                {"field": "price", "sku_id": 90001, "sell_price": 110000},
                {"field": "price", "sku_id": 90002, "sell_price": 110000},
                {"field": "stock", "sku_id": 90003, "amount": 4},
            ],
        )
        _commit(8, job["job_id"])
        result = uzum_write.process_job(8, job["job_id"])
        assert result["ok"] == 3
        row = uzum_jobs.get_job(job["job_id"])
        assert row.status == "done"
        # цены одного продукта ушли ОДНИМ запросом (SendPriceData.skuList)
        price_calls = [c for c in calls if c[0] == "price"]
        assert len(price_calls) == 1
        assert len(price_calls[0][1]["skuList"]) == 2
        assert price_calls[0][1]["productId"] == 5001

    def test_edit_denied_stops_job(self, monkeypatch, _no_task_dispatch):
        """403 SKU_UPDATE на live-commit: джоба стоп, ключ edit_denied (ТЗ 14.2)."""
        uzum_credentials_save = uzum_credentials.set_status
        statuses = []
        monkeypatch.setattr(
            uzum_write.uzum_credentials,
            "set_status",
            lambda uid, status: statuses.append(status) or uzum_credentials_save(uid, status),
        )
        monkeypatch.setattr(
            api, "set_stocks", lambda *a, **kw: (_ for _ in ()).throw(api.UzumEditDenied())
        )
        job = _preview(
            9,
            [
                {"field": "stock", "sku_id": 90001, "amount": 1},
                {"field": "stock", "sku_id": 90002, "amount": 2},
            ],
        )
        _commit(9, job["job_id"])
        result = uzum_write.process_job(9, job["job_id"])
        row = uzum_jobs.get_job(job["job_id"])
        assert row.status == "failed"
        assert "SKU_UPDATE" in (row.error or "")
        assert statuses == ["edit_denied"]
        assert result["failed"] == 2  # обе операции остановлены

    def test_redelivery_noop_while_lease_live(self, monkeypatch, _no_task_dispatch):
        sent = []
        monkeypatch.setattr(api, "set_stocks", lambda uid, t, body: sent.append(body))
        job = _preview(10, [{"field": "stock", "sku_id": 90001, "amount": 5}])
        _commit(10, job["job_id"])
        uzum_write.process_job(10, job["job_id"])
        # повторная доставка той же задачи после успешного завершения — no-op
        assert uzum_write.process_job(10, job["job_id"]) is None
        assert len(sent) == 1

    def test_quota_stopgap(self, monkeypatch, _no_task_dispatch):
        """Квота-заглушка: UZUM_FREE_SKU_PER_MONTH через export_quota дедуп."""
        from database.models import ExportQuotaItem, ExportQuotaUsage

        for m in (ExportQuotaItem, ExportQuotaUsage):
            m.__table__.drop(
                __import__("database.session", fromlist=["engine"]).engine, checkfirst=True
            )
            m.__table__.create(
                __import__("database.session", fromlist=["engine"]).engine, checkfirst=True
            )
        monkeypatch.setattr(settings, "UZUM_FREE_SKU_PER_MONTH", 2, raising=False)
        monkeypatch.setattr(api, "set_stocks", lambda uid, t, body: None)
        job = _preview(
            11,
            [
                {"field": "stock", "sku_id": 90001, "amount": 1},
                {"field": "stock", "sku_id": 90002, "amount": 2},
            ],
        )
        _commit(11, job["job_id"])  # 2 SKU — влезли
        uzum_write.process_job(11, job["job_id"])  # списание после успеха
        with pytest.raises(QuotaExceededError):
            job2 = _preview(11, [{"field": "stock", "sku_id": 90003, "amount": 3}])
            _commit(11, job2["job_id"])  # третий SKU в месяце — мимо
        # повтор той же операции в том же месяце квоту не тратит (дедуп)
        job3 = _preview(11, [{"field": "stock", "sku_id": 90001, "amount": 1}])
        _commit(11, job3["job_id"])

    def test_retry_only_failed(self, monkeypatch, _no_task_dispatch):
        sent = []
        monkeypatch.setattr(api, "set_stocks", lambda uid, t, body: sent.append(body))
        job = _preview(
            12,
            [
                {"field": "stock", "sku_id": 90001, "amount": 1},
                {"field": "stock", "sku_id": 90002, "amount": 2},
            ],
        )
        _commit(12, job["job_id"])
        uzum_write.process_job(12, job["job_id"])
        assert uzum_jobs.get_job(job["job_id"]).status == "done"
        # помечаем одну операцию failed (как после сетевой ошибки)
        with SessionLocal() as db:
            op = db.query(UzumWriteOp).filter_by(job_id=job["job_id"], sku_id=90001).one()
            op.status = "failed"
            op.error = "UZUM_API_UNAVAILABLE: тест"
            op.next_retry_at = utcnow() - timedelta(minutes=1)
            db.commit()
        result = uzum_write.retry(12, job["job_id"])
        assert result["retried"] == 1
        assert uzum_jobs.get_job(job["job_id"]).status == "queued"
        # повторный прогон воркера доводит failed до ok
        uzum_write.process_job(12, job["job_id"])
        with SessionLocal() as db:
            statuses = [
                op.status for op in db.query(UzumWriteOp).filter_by(job_id=job["job_id"]).all()
            ]
        assert statuses.count("ok") == 2

    def test_rollback_reverses_old_values(self, monkeypatch, _no_task_dispatch):
        """Реверс-джоба: старые значения теми же методами + refused[]."""
        sent = []
        monkeypatch.setattr(
            api, "set_prices", lambda uid, t, shop, body: sent.append(("price", body))
        )
        monkeypatch.setattr(api, "set_stocks", lambda uid, t, body: sent.append(("stock", body)))
        job = _preview(
            13,
            [
                {"field": "price", "sku_id": 90001, "sell_price": 200000},  # +100%
                {"field": "stock", "sku_id": 90002, "amount": 50},
            ],
        )
        confirm = [
            g["confirm_id"]
            for r in job["rows"]
            for g in r["guards"]
            if g.get("level") == "confirmable"
        ]
        _commit(13, job["job_id"], confirm=confirm)
        uzum_write.process_job(13, job["job_id"])

        reverse = uzum_write.rollback(13, job["job_id"])
        assert reverse["rollback_of"] == job["job_id"]
        assert reverse["ops"] == 2
        rev_job = uzum_jobs.get_job(reverse["job_id"])
        assert rev_job.kind == "rollback"
        rows = {r["field"]: r for r in rev_job.payload["rows"]}
        assert rows["price"]["new_value"] == "100000"  # старое значение
        assert rows["stock"]["new_value"] == "5"  # старый остаток (90002)

        # реверс-джоба проходит тот же флоу: confirm (отклонение тоже >30%!)
        dev = [
            g["confirm_id"]
            for r in rev_job.payload["rows"]
            for g in r["guards"]
            if g.get("level") == "confirmable"
        ]
        _commit(13, reverse["job_id"], confirm=dev)
        uzum_write.process_job(13, reverse["job_id"])
        # исходные ok-операции получили rolled_back_at
        with SessionLocal() as db:
            originals = db.query(UzumWriteOp).filter_by(job_id=job["job_id"]).all()
            assert all(o.rolled_back_at is not None for o in originals)

    def test_rollback_refuses_unknown_old(self, _no_task_dispatch):
        job = _preview(14, [{"field": "stock", "sku_id": 90001, "amount": 1}])
        _commit(14, job["job_id"])
        uzum_write.process_job(14, job["job_id"])
        with SessionLocal() as db:
            db.query(UzumWriteOp).filter_by(job_id=job["job_id"]).update({"old_value": None})
            db.commit()
        with pytest.raises(AppException) as e:
            uzum_write.rollback(14, job["job_id"])
        assert e.value.error_code == "UZUM_NOTHING_TO_ROLLBACK"


# ---------------------------------------------------------------------------
# Ретеншн ledger
# ---------------------------------------------------------------------------


class TestPurge:
    def test_purge_removes_only_terminal_old(self, _no_task_dispatch):
        with SessionLocal() as db:
            old = utcnow() - timedelta(days=uzum_write.OP_RETENTION_DAYS + 1)
            db.add(
                UzumWriteOp(
                    user_id=99,
                    job_id="j-old",
                    field="stock",
                    idempotency_key="k1",
                    status="ok",
                    created_at=old,
                )
            )
            db.add(
                UzumWriteOp(
                    user_id=99,
                    job_id="j-old2",
                    field="stock",
                    idempotency_key="k2",
                    status="pending",
                    created_at=old,
                )
            )
            db.add(
                UzumWriteOp(
                    user_id=99,
                    job_id="j-old3",
                    field="stock",
                    idempotency_key="k3",
                    status="failed",
                    created_at=old,
                )
            )
            db.commit()
        removed = uzum_write.purge_old_ops()
        assert removed == 1
        with SessionLocal() as db:
            statuses = sorted(
                op.status for op in db.query(UzumWriteOp).filter(UzumWriteOp.user_id == 99).all()
            )
        assert statuses == ["failed", "pending"]  # незавершённые живут
