"""E2E синхронизации (Коммит 15): настройки opt-in + тик + артефакт.

Контракты ТЗ:
  - настройки: всё off по умолчанию; TG требует chat_id + consent;
    auto_commit без явного consent НЕ включается;
  - честность auto-commit: авто_commit_available=false (до 14/9), тик
    ничего не публикует молча;
  - тик: дедуп (user, platform, date); полный прайс-лист (merge) или
    skip + уведомление при устаревшем снапшоте;
  - артефакт: подписанная ссылка (авторизованный владелец).
"""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest

from core.time import utcnow
from database.models import KaspiCatalogItem, Product, SyncRun
from database.session import SessionLocal
from services import sync_scheduler
from tests.e2e.conftest import login_headers, register_user


def _user(client, tag):
    username = f"sync-{tag}-{uuid.uuid4().hex[:6]}"
    assert register_user(client, username).status_code == 201
    headers = login_headers(client, username)
    from database.models import User

    with SessionLocal() as db:
        uid = db.query(User).filter(User.username == username).one().id
    return uid, headers


@pytest.fixture()
def tick_env(monkeypatch, tmp_path):
    """Тик против e2e-БД; артефакты в tmp; notify перехвачен."""
    notifications = []
    monkeypatch.setattr(
        sync_scheduler, "redis_client", _MiniRedis(), raising=False
    )
    monkeypatch.setattr(
        sync_scheduler.notifications,
        "notify",
        lambda user_id, kind, text: notifications.append({"user_id": user_id, "kind": kind, "text": text})
        or True,
    )
    monkeypatch.setattr(sync_scheduler.lane, "kaspi_files_dir", lambda: tmp_path)
    return notifications


class _MiniRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, ex=None):
        self.store[key] = value

    def get(self, key):
        return self.store.get(key)


class TestSettingsApi:
    def test_defaults_all_off(self, client):
        _, headers = _user(client, "s0")
        r = client.get("/api/sync/settings", headers=headers)
        assert r.status_code == 200
        item = r.json()["items"][0]
        assert item["platform"] == "kaspi"
        assert item["enabled"] is False
        assert item["auto_commit"] is False
        assert item["auto_commit_available"] is False  # честно: до 14/9
        assert item["tg_enabled"] is False

    def test_auto_commit_requires_explicit_consent(self, client):
        _, headers = _user(client, "s1")
        # включаем auto_commit БЕЗ consent → остаётся выключен
        r = client.put(
            "/api/sync/settings",
            json={"platform": "kaspi", "enabled": True, "auto_commit": True,
                  "auto_commit_consent": False},
            headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["auto_commit"] is False

        # с явным consent → включён (но available=false — поведение честное)
        r = client.put(
            "/api/sync/settings",
            json={"platform": "kaspi", "enabled": True, "auto_commit": True,
                  "auto_commit_consent": True},
            headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["auto_commit"] is True
        assert r.json()["auto_commit_available"] is False

    def test_tg_requires_chat_id_and_consent(self, client):
        _, headers = _user(client, "s2")
        r = client.put(
            "/api/sync/settings",
            json={"platform": "kaspi", "enabled": True,
                  "tg_chat_id": "12345", "tg_consent": True},
            headers=headers,
        )
        assert r.status_code == 200
        assert r.json()["tg_enabled"] is True

        # мусорный chat_id — 400
        r = client.put(
            "/api/sync/settings",
            json={"platform": "kaspi", "tg_chat_id": "abc", "tg_consent": True},
            headers=headers,
        )
        assert r.status_code == 400

        # чужая площадка — 400
        r = client.put(
            "/api/sync/settings",
            json={"platform": "ozon", "enabled": True},
            headers=headers,
        )
        assert r.status_code == 400

    def test_anonymous_401(self, client):
        assert client.get("/api/sync/settings").status_code == 401


class TestTickE2E:
    def test_full_flow_daily_tick(self, client, tick_env):
        uid, headers = _user(client, "t1")
        assert (
            client.put(
                "/api/sync/settings",
                json={"platform": "kaspi", "enabled": True, "preset": "daily"},
                headers=headers,
            ).status_code
            == 200
        )
        # снапшот свежий + товар
        with SessionLocal() as db:
            db.add(
                KaspiCatalogItem(
                    user_id=uid, sku="SYNC1", model="Карточка снапшота",
                    brand="B", price=500, pp={"PP1": 3}, uploaded_at=utcnow(),
                )
            )
            db.add(
                Product(
                    user_id=uid, name="Товар тика", source="ozon",
                    price=Decimal("1200"), status="success", sku="SYNCP",
                    brand="B", stock=2, photos=[],
                )
            )
            db.commit()

        stats = sync_scheduler.run_sync_tick()
        assert stats["done"] == 1
        # уведомление «прайс-лист готов» с подписанной ссылкой
        notify = [n for n in tick_env if n["kind"] == "sync_pricelist_ready"]
        assert notify and "/api/sync/artifact/" in notify[0]["text"]

        # полный каталог: товар + карточка снапшота
        token = notify[0]["text"].split("/api/sync/artifact/")[1].split()[0]
        r = client.get(f"/api/sync/artifact/{token}", headers=headers)
        assert r.status_code == 200
        assert "SYNCP" in r.text and "SYNC1" in r.text

        # дедуп: повторный тик в тот же день ничего не добавляет
        with SessionLocal() as db:
            before = db.query(SyncRun).filter(SyncRun.user_id == uid).count()
        sync_scheduler.run_sync_tick()
        with SessionLocal() as db:
            after = db.query(SyncRun).filter(SyncRun.user_id == uid).count()
        assert before == after == 1

        # история запусков видна владельцу
        runs = client.get("/api/sync/runs", headers=headers)
        assert runs.status_code == 200
        assert runs.json()["items"][0]["status"] == "done"

    def test_stale_snapshot_skip_with_alert(self, client, tick_env):
        uid, headers = _user(client, "t2")
        assert (
            client.put(
                "/api/sync/settings",
                json={"platform": "kaspi", "enabled": True},
                headers=headers,
            ).status_code
            == 200
        )
        with SessionLocal() as db:
            db.add(
                KaspiCatalogItem(
                    user_id=uid, sku="OLD1", model="m", brand="b",
                    price=1, pp={}, uploaded_at=utcnow() - timedelta(hours=30),
                )
            )
            db.commit()

        stats = sync_scheduler.run_sync_tick()
        assert stats["skipped_stale_snapshot"] == 1
        assert any("снапшот" in n["text"].lower() for n in tick_env)

        with SessionLocal() as db:
            run = db.query(SyncRun).filter(SyncRun.user_id == uid).one()
            assert run.status == "skipped_stale_snapshot"

    def test_dead_artifact_link_410(self, client):
        _, headers = _user(client, "t3")
        r = client.get("/api/sync/artifact/no-such-token", headers=headers)
        assert r.status_code == 410


class TestAdminSync:
    def test_admin_list_settings_and_runs(self, client, admin_headers, tick_env):
        uid, headers = _user(client, "a1")
        assert (
            client.put(
                "/api/sync/settings",
                json={"platform": "kaspi", "enabled": True,
                      "tg_chat_id": "777000", "tg_consent": True},
                headers=headers,
            ).status_code
            == 200
        )
        with SessionLocal() as db:
            db.add(
                KaspiCatalogItem(
                    user_id=uid, sku="ADM1", model="m", brand="b",
                    price=1, pp={}, uploaded_at=utcnow(),
                )
            )
            db.commit()
        sync_scheduler.run_sync_tick()

        r = client.get("/api/admin/sync", headers=admin_headers)
        assert r.status_code == 200
        body = r.json()
        assert body["settings"] and body["settings"][0]["tg"] is True
        # chat_id замаскирован — полный ID не светится
        assert "777000" not in str(body["settings"][0]["tg_chat_masked"])
        assert body["runs"]

        # обычному пользователю админ-эндпоинт закрыт
        _, user_h = _user(client, "a2")
        assert client.get("/api/admin/sync", headers=user_h).status_code == 403
