"""E2E write-контура Kaspi (Коммит 13).

Контракты ТЗ:
  - dry-run: НОЛЬ write-вызовов (мок create_import роняет тест);
  - commit: guard-подтверждения (409 без confirm_guards), ledger,
    идемпотентность (дубль ключа → skipped без вызова), квота 'kaspi';
  - модерация: apply_import_result → ok/failed по SKU;
  - retry: только failed;
  - rollback: статус rolled_back + инструкции (API не удаляет карточки);
  - аудит: ops-лист только свой (ownership), токен не в логах/аудите;
  - авто-feed: полный каталог (merge со снапшотом), 409 при устаревшем
    снапшоте, честный 404 по мусорному токену, opt-in consent.

Redis — фейк; сетевые вызовы Kaspi закрыты моками; celery — eager-подмена.
"""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest

from core.config import settings
from core.time import utcnow
from database.models import KaspiWriteOp, Product
from database.session import SessionLocal
from services import kaspi_api_client as api
from services import kaspi_file_lane as lane
from services import kaspi_specs, kaspi_write
from tests.e2e.test_public_preview_flow import FakeRedis


def _err_code(r) -> str:
    return (r.json().get("error") or {}).get("code", "")


@pytest.fixture()
def write_env(monkeypatch):
    """Флаг + ключи + фейк Redis (с nx для user-lock) + закрытая сеть."""
    from cryptography.fernet import Fernet

    class NxRedis(FakeRedis):
        """set(nx=True) для user-lock (kaspi_write._UserLock)."""

        def set(self, key, value, ex=None, keepttl=False, nx=False):
            if nx:
                with self._lock:
                    if self._entry(key) is not None:
                        return None
            super().set(key, value, ex=ex, keepttl=keepttl)
            return True

    fake = NxRedis()
    monkeypatch.setattr(settings, "KASPI_API_ENABLED", True, raising=False)
    monkeypatch.setattr(
        settings, "KASPI_TOKEN_ENC_KEY", Fernet.generate_key().decode(), raising=False
    )
    monkeypatch.setattr(kaspi_write, "redis_client", fake)
    monkeypatch.setattr(api, "redis_client", fake)
    monkeypatch.setattr(kaspi_specs, "redis_client", fake)

    # Ноль реальной сети: любые попытки — провал теста
    def _no_network(*a, **kw):
        raise AssertionError("E2E: реальный сетевой вызов Kaspi API!")

    monkeypatch.setattr(api.httpx, "Client", _no_network)

    # Токен: валиден (validate_token мок), справочники мока
    monkeypatch.setattr(api, "validate_token", lambda uid, t: True)
    monkeypatch.setattr(
        kaspi_specs, "get_categories",
        lambda uid, t: [
            {"code": "Master - Exercise notebooks", "title": "Тетради"},
            {"code": "Master - Blenders", "title": "Блендеры"},
        ],
    )
    monkeypatch.setattr(kaspi_specs, "get_attributes", lambda uid, t, c: [])
    monkeypatch.setattr(
        kaspi_specs, "get_attribute_values", lambda uid, t, c, a: []
    )

    # Импорт-задача: eager — «выполняется» мгновенно, create_import мокнут
    dispatched = []

    class EagerImportTask:
        @staticmethod
        def apply_async(args, queue=None, **kw):
            dispatched.append({"args": args, "queue": queue})
            return type("R", (), {"id": args[2]})()

    import tasks

    # kaspi_write импортирует задачу ЛЕНИВО внутри функций (from tasks
    # import kaspi_api_import_task) — достаточно патча на пакете tasks
    monkeypatch.setattr(tasks, "kaspi_api_import_task", EagerImportTask)

    # create_import тоже не должен звуться (dry-run тест); для commit — мок
    created_imports = []

    def _fake_create_import(uid, token, items):
        created_imports.append(items)
        return {"code": f"imp-{len(created_imports)}", "status": "UPLOADED"}

    monkeypatch.setattr(api, "create_import", _fake_create_import)
    return {"redis": fake, "dispatched": dispatched, "created": created_imports}


def _user(client, tag):
    username = f"kaspiw-{tag}-{uuid.uuid4().hex[:6]}"
    from tests.e2e.conftest import login_headers, register_user

    assert register_user(client, username).status_code == 201
    headers = login_headers(client, username)
    with SessionLocal() as db:
        uid = db.query(Product).filter(Product.user_id.isnot(None)).first()  # noqa
    from database.models import User

    with SessionLocal() as db:
        uid = db.query(User).filter(User.username == username).one().id
    return uid, headers


def _seed_products(user_id: int, count=1, **over):
    with SessionLocal() as db:
        ids = []
        for i in range(count):
            data = {
                "user_id": user_id,
                "name": f"Тетрадь в клетку {i}",
                "source": "ozon",
                "price": Decimal("1500"),
                "status": "success",
                "sku": f"NOTEBOOK{i}",
                "brand": "Erich Krause",
                # уникальные штрихкоды: одинаковые в партии = DUPLICATE_BARCODE
                "barcode": f"46{i:02d}1234567893",
                "stock": 10,
                "photos": ["https://cdn.example.com/1.jpg"],
            }
            data.update(over)
            p = Product(**data)
            db.add(p)
            db.flush()
            ids.append(p.id)
        db.commit()
    return ids


def _save_token(client, headers):
    r = client.post(
        "/api/kaspi-api/credentials",
        json={"token": f"kps-{uuid.uuid4().hex}"},
        headers=headers,
    )
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Dry-run: ноль write-вызовов
# ---------------------------------------------------------------------------


class TestDryRun:
    def test_preview_zero_write_calls(self, client, write_env):
        uid, headers = _user(client, "dr")
        ids = _seed_products(uid, 2)
        _save_token(client, headers)

        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids, "category": "Master - Exercise notebooks"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "dryrun"
        assert body["summary"]["would_create"] == 2
        # НОЛЬ вызовов создания и НОЛЬ постановок в очередь
        assert write_env["created"] == []
        assert write_env["dispatched"] == []

    def test_preview_requires_token(self, client, write_env):
        uid, headers = _user(client, "dr2")
        ids = _seed_products(uid, 1)
        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids},
            headers=headers,
        )
        assert r.status_code == 409
        assert _err_code(r) == "KASPI_TOKEN_MISSING"

    def test_flag_off_404(self, client, user_headers, monkeypatch):
        monkeypatch.setattr(settings, "KASPI_API_ENABLED", False, raising=False)
        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": [1]},
            headers=user_headers,
        )
        assert r.status_code == 404
        assert _err_code(r) == "KASPI_API_DISABLED"


# ---------------------------------------------------------------------------
# Commit: guards → ledger → идемпотентность → квота
# ---------------------------------------------------------------------------


class TestCommit:
    def _preview(self, client, headers, uid, category="Master - Exercise notebooks"):
        ids = _seed_products(uid, 1)
        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids, "category": category},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        return r.json()["job_id"], ids

    def test_commit_happy_path_and_ledger(self, client, write_env):
        uid, headers = _user(client, "c1")
        _save_token(client, headers)
        job_id, ids = self._preview(client, headers, uid)

        r = client.post(
            "/api/kaspi-write/commit",
            json={"job_id": job_id, "confirm_guards": []},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["summary"]["pending"] == 1
        assert write_env["dispatched"], "задача должна уйти в очередь kaspi_api"
        assert write_env["dispatched"][0]["queue"] == "kaspi_api"

        # ledger: одна pending-операция
        with SessionLocal() as db:
            ops = db.query(KaspiWriteOp).filter(KaspiWriteOp.job_id == job_id).all()
            assert len(ops) == 1 and ops[0].status == "pending"

    def test_duplicate_key_is_skipped_without_call(self, client, write_env):
        """Дубль (тот же товар, то же тело, тот же день) → skipped БЕЗ вызова."""
        uid, headers = _user(client, "c2")
        _save_token(client, headers)
        job_id, ids = self._preview(client, headers, uid)

        first = client.post(
            "/api/kaspi-write/commit", json={"job_id": job_id}, headers=headers
        )
        assert first.status_code == 200
        assert first.json()["summary"]["pending"] == 1

        # модерация завершилась успешно → op = ok
        kaspi_write.apply_import_result(
            uid,
            {
                "job_id": job_id,
                "import_code": "imp-1",
                "result": {"total": 1, "result": {"NOTEBOOK0": {"state": "FINISHED"}}},
            },
        )

        # повторный commit той же джобы (дабл-клик) → skipped, без новой отправки
        second = client.post(
            "/api/kaspi-write/commit", json={"job_id": job_id}, headers=headers
        )
        assert second.status_code == 200
        assert second.json()["summary"]["skipped"] == 1
        assert second.json()["summary"]["pending"] == 0
        assert len(write_env["dispatched"]) == 1  # НОВОЙ постановки не было

    def test_confirmable_guard_requires_confirmation(self, client, write_env):
        """Цена +67% против карточки снапшота → 409 без confirm_guards."""
        from database.models import KaspiCatalogItem

        uid, headers = _user(client, "c3")
        _save_token(client, headers)
        ids = _seed_products(uid, 1, price=Decimal("2500"))
        with SessionLocal() as db:
            db.add(
                KaspiCatalogItem(
                    user_id=uid, sku="NOTEBOOK0", model="Тетрадь в клетку 0",
                    brand="Erich Krause", price=1500, pp={}, uploaded_at=utcnow(),
                )
            )
            db.commit()

        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids, "category": "Master - Exercise notebooks"},
            headers=headers,
        )
        assert r.status_code == 200
        job_id = r.json()["job_id"]
        summary = r.json()["summary"]
        assert "PRICE_DEVIATION" in summary["confirmable"]

        # без подтверждения — 409
        denied = client.post(
            "/api/kaspi-write/commit", json={"job_id": job_id}, headers=headers
        )
        assert denied.status_code == 409
        assert _err_code(denied) == "KASPI_WRITE_GUARD"

        # с подтверждением — отправка
        ok = client.post(
            "/api/kaspi-write/commit",
            json={"job_id": job_id, "confirm_guards": ["PRICE_DEVIATION"]},
            headers=headers,
        )
        assert ok.status_code == 200, ok.text

    def test_blocked_products_are_audited_not_sent(self, client, write_env):
        uid, headers = _user(client, "c4")
        _save_token(client, headers)
        ids = _seed_products(uid, 1, price=Decimal("0"))  # blocking BAD_PRICE

        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids, "category": "Master - Blenders"},
            headers=headers,
        )
        job_id = r.json()["job_id"]
        assert r.json()["summary"]["blocked"] == 1

        r = client.post(
            "/api/kaspi-write/commit", json={"job_id": job_id}, headers=headers
        )
        assert r.status_code == 200
        assert r.json()["summary"]["blocked"] == 1
        assert not write_env["dispatched"]  # отправки не было

        # аудит: blocked-операция записана
        with SessionLocal() as db:
            op = db.query(KaspiWriteOp).filter(KaspiWriteOp.job_id == job_id).one()
            assert op.status == "blocked"
            assert "BAD_PRICE" in (op.error or "") or "цен" in (op.error or "").lower()


# ---------------------------------------------------------------------------
# Модерация → retry → rollback → аудит
# ---------------------------------------------------------------------------


class TestModerationAndRollback:
    def _committed_job(self, client, write_env, headers, uid):
        _save_token(client, headers)
        ids = _seed_products(uid, 2)
        r = client.post(
            "/api/kaspi-write/preview",
            json={"product_ids": ids, "category": "Master - Exercise notebooks"},
            headers=headers,
        )
        job_id = r.json()["job_id"]
        r = client.post(
            "/api/kaspi-write/commit", json={"job_id": job_id}, headers=headers
        )
        assert r.status_code == 200
        return job_id

    def test_partial_failure_retry_only_failed(self, client, write_env):
        """Один SKU прошёл, второй нет → retry отправляет ТОЛЬКО failed."""
        uid, headers = _user(client, "m1")
        job_id = self._committed_job(client, write_env, headers, uid)

        # частичный провал модерации
        kaspi_write.apply_import_result(
            uid,
            {
                "job_id": job_id,
                "import_code": "imp-1",
                "result": {
                    "total": 2,
                    "result": {
                        "NOTEBOOK0": {"state": "FINISHED"},
                        "NOTEBOOK1": {"state": "ERROR"},
                    },
                },
            },
        )
        with SessionLocal() as db:
            statuses = {
                o.sku: o.status
                for o in db.query(KaspiWriteOp).filter(KaspiWriteOp.job_id == job_id)
            }
        assert statuses == {"NOTEBOOK0": "ok", "NOTEBOOK1": "failed"}

        # backoff ещё не прошёл → retry честно отказывает
        r = client.post("/api/kaspi-write/retry", json={"job_id": job_id}, headers=headers)
        assert r.status_code == 200
        assert r.json()["retried"] == 0

        # время прошло → retry только failed
        with SessionLocal() as db:
            op = db.query(KaspiWriteOp).filter(
                KaspiWriteOp.job_id == job_id, KaspiWriteOp.status == "failed"
            ).one()
            op.next_retry_at = utcnow() - timedelta(minutes=1)
            db.commit()

        before = len(write_env["dispatched"])
        r = client.post("/api/kaspi-write/retry", json={"job_id": job_id}, headers=headers)
        assert r.status_code == 200
        assert r.json()["retried"] == 1
        assert len(write_env["dispatched"]) == before + 1
        # в повторной отправке — только один товар
        args = write_env["dispatched"][-1]["args"]
        assert len(args[1]) == 1 and args[1][0]["sku"] == "NOTEBOOK1"

    def test_rollback_chain_and_instructions(self, client, write_env):
        uid, headers = _user(client, "m2")
        job_id = self._committed_job(client, write_env, headers, uid)
        kaspi_write.apply_import_result(
            uid,
            {
                "job_id": job_id,
                "import_code": "imp-1",
                "result": {"total": 2, "result": {"NOTEBOOK0": {"state": "FINISHED"}}},
            },
        )

        r = client.post("/api/kaspi-write/rollback", json={"job_id": job_id}, headers=headers)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["rolled_back"] == 2  # ok + не получивший статуса
        assert body["instructions"], "инструкции ручной деактивации обязательны"
        assert "Kaspi API не даёт удалить" in body["honest_note"]
        assert "не откатывается" in body["barcode_note"]

        with SessionLocal() as db:
            ops = db.query(KaspiWriteOp).filter(KaspiWriteOp.job_id == job_id).all()
            assert all(o.status == "rolled_back" and o.rolled_back_at for o in ops)

    def test_ops_ledger_ownership(self, client, write_env):
        uid, headers = _user(client, "m3a")
        _, other_headers = _user(client, "m3b")
        job_id = self._committed_job(client, write_env, headers, uid)

        mine = client.get("/api/kaspi-write/ops", headers=headers)
        assert mine.status_code == 200
        assert mine.json()["total"] >= 1

        # чужой ledger пуст (ownership), токен не светится нигде
        alien = client.get("/api/kaspi-write/ops", headers=other_headers)
        assert alien.status_code == 200
        assert alien.json()["total"] == 0

        jobs = client.get(f"/api/kaspi-write/jobs/{job_id}", headers=other_headers)
        assert jobs.status_code == 404  # IDOR: чужая джоба = несуществующая

    def test_job_status_shows_summary(self, client, write_env):
        uid, headers = _user(client, "m4")
        job_id = self._committed_job(client, write_env, headers, uid)
        r = client.get(f"/api/kaspi-write/jobs/{job_id}", headers=headers)
        assert r.status_code == 200
        assert r.json()["summary"]["pending"] == 2


# ---------------------------------------------------------------------------
# Авто-feed: полный каталог / 409 stale / 404 мусор
# ---------------------------------------------------------------------------


class TestFeed:
    def _snapshot(self, uid, fresh=True):
        from database.models import KaspiCatalogItem

        with SessionLocal() as db:
            db.add(
                KaspiCatalogItem(
                    user_id=uid,
                    sku="SNAP1",
                    model="Карточка только в кабинете",
                    brand="Brand",
                    price=900,
                    pp={"PP1": 5},
                    uploaded_at=utcnow() if fresh else utcnow() - timedelta(hours=30),
                )
            )
            db.commit()

    def test_enable_requires_consent(self, client, write_env):
        uid, headers = _user(client, "f0")
        r = client.post("/api/kaspi-write/feed", json={"consent": False}, headers=headers)
        assert r.status_code == 400
        assert _err_code(r) == "CONSENT_REQUIRED"

    def test_feed_full_catalog_and_stale_409(self, client, write_env):
        uid, headers = _user(client, "f1")
        _seed_products(uid, 1)  # наш NOTEBOOK0
        self._snapshot(uid, fresh=True)

        r = client.post(
            "/api/kaspi-write/feed",
            json={"consent": True, "company": "Test Co", "merchantid": "M1"},
            headers=headers,
        )
        assert r.status_code == 200, r.text
        url = r.json()["feed_url"]
        assert "/api/public/kaspi-feed/" in url and url.endswith(".xml")

        xml = client.get(url)
        assert xml.status_code == 200
        body = xml.text
        # ПОЛНЫЙ каталог: и наш товар, и карточка снапшота (merge)
        assert "NOTEBOOK0" in body
        assert "SNAP1" in body
        assert xml.headers["cache-control"] == "no-store"

        # снапшот устарел → 409, частичный файл не отдаём
        from database.models import KaspiCatalogItem

        with SessionLocal() as db:
            db.query(KaspiCatalogItem).filter(
                KaspiCatalogItem.user_id == uid
            ).update({"uploaded_at": utcnow() - timedelta(hours=30)})
            db.commit()
        stale = client.get(url)
        assert stale.status_code == 409
        assert _err_code(stale) == "KASPI_FEED_STALE"

    def test_garbage_token_404_and_revoke(self, client, write_env):
        assert client.get("/api/public/kaspi-feed/garbage.xml").status_code == 404

        uid, headers = _user(client, "f2")
        self._snapshot(uid)
        r = client.post("/api/kaspi-write/feed", json={"consent": True}, headers=headers)
        url = r.json()["feed_url"]

        revoked = client.delete("/api/kaspi-write/feed", headers=headers)
        assert revoked.status_code == 200
        assert client.get(url).status_code == 404  # ссылка умерла

    def test_token_not_in_audit_or_logs(self, client, write_env, caplog):
        uid, headers = _user(client, "f3")
        self._snapshot(uid)
        import logging

        with caplog.at_level(logging.DEBUG):
            r = client.post(
                "/api/kaspi-write/feed", json={"consent": True}, headers=headers
            )
        url = r.json()["feed_url"]
        token = url.rsplit("/", 1)[1].removesuffix(".xml")
        assert token not in caplog.text
        with SessionLocal() as db:
            rows = db.execute(
                __import__("sqlalchemy").text("SELECT token_hash FROM kaspi_feed_tokens")
            ).scalars().all()
        assert rows and all(token not in h for h in rows)  # только sha256


# ---------------------------------------------------------------------------
# Прайс-лист: дифф-предпросмотр файловой полосы
# ---------------------------------------------------------------------------


@pytest.fixture()
def lane_redis(monkeypatch, tmp_path):
    """Фейк для файловой полосы: джобы в Redis-фейке, файлы в tmp."""
    from tests.e2e.test_kaspi_flow import FakeRedis

    fake = FakeRedis()
    monkeypatch.setattr(lane, "redis_client", fake)
    monkeypatch.setattr(lane, "kaspi_files_dir", lambda: tmp_path)
    return fake


class TestPricelistDiffPreview:
    def test_diff_in_preview_and_confirm(self, client, lane_redis, user_headers):
        """Дифф появляется в предпросмотре полосы и фиксируется после confirm."""
        uid = _uid_of(user_headers)
        ids = []
        with SessionLocal() as db:
            for i, price in enumerate((1000, 2000)):
                p = Product(
                    user_id=uid, name=f"Товар {i}", source="ozon",
                    price=Decimal(price), status="success", sku=f"PL{i}",
                    brand="B", stock=1, photos=[],
                )
                db.add(p)
                db.flush()
                ids.append(p.id)
            db.commit()

        queued = client.post(
            "/api/kaspi/queue",
            json={"product_ids": ids, "warehouses": [{"store_id": "PP1", "stock": 3}]},
            headers=user_headers,
        )
        assert queued.status_code == 200, queued.text
        job = queued.json()
        # первый файл: дифф «без базы» — всё добавится
        assert job["diff"]["has_previous_file"] is False
        assert job["diff"]["added_count"] == 2

        confirmed = client.post(
            "/api/kaspi/confirm",
            json={"job_id": job["job_id"]},
            headers=user_headers,
        )
        assert confirmed.status_code == 200, confirmed.text
        # дифф подтверждения считается ДО записи состояния: всё ещё «добавится»
        assert confirmed.json()["diff"]["added_count"] == 2

        # повторная сборка с изменённой ценой → changed в диффе
        with SessionLocal() as db:
            db.query(Product).filter(Product.id == ids[0]).update({"price": Decimal("1500")})
            db.commit()
        again = client.post(
            "/api/kaspi/queue",
            json={"product_ids": ids, "warehouses": [{"store_id": "PP1", "stock": 3}]},
            headers=user_headers,
        )
        diff = again.json()["diff"]
        assert diff["has_previous_file"] is True
        assert diff["changed_count"] == 1
        assert diff["changed"][0] == {"sku": "PL0", "old": 1000, "new": 1500}

    def test_pricelist_preview_endpoint(self, client, lane_redis, user_headers):
        """POST /api/kaspi/pricelist/preview — дифф-предпросмотр джобы полосы."""
        uid = _uid_of(user_headers)
        ids = []
        with SessionLocal() as db:
            p = Product(
                user_id=uid, name="Товар X", source="ozon", price=Decimal("777"),
                status="success", sku="PLX", brand="B", stock=1, photos=[],
            )
            db.add(p)
            db.flush()
            ids.append(p.id)
            db.commit()

        queued = client.post(
            "/api/kaspi/queue",
            json={"product_ids": ids, "warehouses": [{"store_id": "PP1", "stock": 1}]},
            headers=user_headers,
        )
        job_id = queued.json()["job_id"]

        r = client.post(
            "/api/kaspi/pricelist/preview", json={"job_id": job_id}, headers=user_headers
        )
        assert r.status_code == 200, r.text
        assert r.json()["diff"]["added_count"] == 1

        # чужая джоба = 404 (IDOR)
        _, other_headers = _user(client, "plother")
        r = client.post(
            "/api/kaspi/pricelist/preview", json={"job_id": job_id}, headers=other_headers
        )
        assert r.status_code == 404


def _uid_of(headers):
    # python-jose — тот же декодер, что кодирует токены в core/auth.py
    # (PyJWT в requirements-test.txt отсутствует: ModuleNotFoundError на машине
    # разработчика без ручной установки; jose гарантированно установлен,
    # его импортирует само приложение).
    from jose import JWTError, jwt

    from core.config import settings

    token = headers["Authorization"].removeprefix("Bearer ")
    try:
        payload = jwt.decode(
            token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM]
        )
    except JWTError as e:  # pragma: no cover — e2e-токены всегда валидны
        raise AssertionError(f"e2e-токен не декодируется: {e}") from e
    return int(payload["sub"])
