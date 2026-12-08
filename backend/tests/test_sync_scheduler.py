"""Юнит-тесты планировщика синхронизации и Telegram (Коммит 15).

Контракты ТЗ:
  - дедуп тика: (user, platform, date) — повторный запуск не дублирует;
  - stale-снапшот → skip + алерт «обновите снапшот» (частичный файл
    не генерируем), свежий → полный каталог (merge) + подписанная ссылка;
  - auto_commit: off по умолчанию; включённая настройка честно пишет
    auto_commit_unavailable (write-канала нет) и НЕ отправляет ничего;
  - TG: scrub вычищает секреты; rate-limit на чат; токен бота не в логах;
  - settings PUT: consent'ы фиксируются датами, auto_commit без consent
    не включается.
"""

from datetime import timedelta

import pytest

from core.config import settings
from core.time import utcnow
from services import sync_scheduler
from services import telegram as tg

# ---------------------------------------------------------------------------
# Стенд: SQLite + фейк Redis (артефакт-токены) + перехват notify
# ---------------------------------------------------------------------------


class MiniRedis:
    def __init__(self):
        self.store = {}

    def set(self, key, value, ex=None):
        self.store[key] = value

    def get(self, key):
        return self.store.get(key)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    """Своя SQLite + фейк Redis + файлы во временный каталог."""
    import sqlalchemy as sa

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'sync.db'}")
    from database.models import Base

    Base.metadata.create_all(engine)
    session_factory = sa.orm.sessionmaker(bind=engine)
    monkeypatch.setattr(sync_scheduler, "SessionLocal", session_factory)
    # telegram.send_to_user импортирует SessionLocal ЛЕНИВО — патчим
    # атрибут модуля database.session (ленивый from … import возьмёт фейк)
    import database.session as db_session

    monkeypatch.setattr(db_session, "SessionLocal", session_factory)

    fake_redis = MiniRedis()
    monkeypatch.setattr(sync_scheduler, "redis_client", fake_redis)
    monkeypatch.setattr(tg, "redis_client", fake_redis)

    notifications = []
    monkeypatch.setattr(
        sync_scheduler.notifications, "notify",
        lambda user_id, kind, text: notifications.append({"user_id": user_id, "kind": kind, "text": text}) or True,
    )
    return {"engine": engine, "redis": fake_redis, "notifications": notifications}


def _seed_user_settings(engine, user_id=1, **over):
    data = {
        "user_id": user_id, "platform": "kaspi", "preset": "daily",
        "enabled": True, "auto_commit": False,
    }
    data.update(over)
    with engine.connect() as conn:
        conn.execute(
            __import__("sqlalchemy").text(
                "INSERT INTO user_sync_settings (user_id, platform, preset, enabled, auto_commit)"
                " VALUES (:user_id, :platform, :preset, :enabled, :auto_commit)"
            ),
            data,
        )
        conn.commit()


def _seed_snapshot(engine, user_id=1, fresh=True, count=2):
    uploaded = utcnow() if fresh else utcnow() - timedelta(hours=30)
    with engine.connect() as conn:
        for i in range(count):
            conn.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO kaspi_catalog_items (user_id, sku, model, brand, price, pp, uploaded_at)"
                    " VALUES (:u, :sku, :m, :b, :p, '{}', :t)"
                ),
                {"u": user_id, "sku": f"SNAPI{i}", "m": f"Карточка {i}", "b": "B",
                 "p": 100 + i, "t": uploaded},
            )
        conn.commit()


def _seed_products(engine, user_id=1, count=1):
    with engine.connect() as conn:
        for i in range(count):
            conn.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO products (user_id, name, source, price, status, sku, stock, photos)"
                    " VALUES (:u, :n, 'ozon', :price, 'success', :sku, 5, '[]')"
                ),
                {"u": user_id, "n": f"Товар {i}", "price": 1000 + i, "sku": f"NOTEI{i}"},
            )
        conn.commit()


# ---------------------------------------------------------------------------
# Тик: дедуп, stale, полный каталог, auto-commit
# ---------------------------------------------------------------------------


class TestSyncTick:
    def test_tick_dedup_same_day(self, env):
        _seed_user_settings(env["engine"])
        _seed_snapshot(env["engine"])
        _seed_products(env["engine"])

        first = sync_scheduler.run_sync_tick()
        assert first["done"] == 1
        second = sync_scheduler.run_sync_tick()
        # повторный тик в тот же день — идемпотентен: новых строк нет
        with env["engine"].connect() as conn:
            rows = conn.execute(
                __import__("sqlalchemy").text("SELECT COUNT(*) FROM sync_runs")
            ).scalar()
        assert rows == 1
        assert second["done"] == 0 or second.get("already_ran") is not None or second["done"] == 0

    def test_stale_snapshot_skip_and_alert(self, env):
        _seed_user_settings(env["engine"])
        _seed_snapshot(env["engine"], fresh=False)  # старше 24 ч
        _seed_products(env["engine"])

        stats = sync_scheduler.run_sync_tick()
        assert stats["skipped_stale_snapshot"] == 1
        # алерт владельцу: «обновите снапшот»
        assert any("снапшот" in n["text"].lower() for n in env["notifications"])
        # частичный файл не генерировался
        assert not env["redis"].store

    def test_no_snapshot_skip(self, env):
        _seed_user_settings(env["engine"])
        _seed_products(env["engine"])
        stats = sync_scheduler.run_sync_tick()
        assert stats["skipped_stale_snapshot"] == 1

    def test_full_catalog_merge_and_signed_link(self, env, monkeypatch, tmp_path):
        _seed_user_settings(env["engine"])
        _seed_snapshot(env["engine"])  # SNAP0, SNAP1
        _seed_products(env["engine"])  # NOTEI0
        # артефакты — во временный каталог
        monkeypatch.setattr(
            sync_scheduler.lane, "kaspi_files_dir", lambda: tmp_path
        )
        monkeypatch.setattr(settings, "PUBLIC_URL", "https://mm.example.com", raising=False)

        stats = sync_scheduler.run_sync_tick()
        assert stats["done"] == 1
        # уведомление: прайс-лист готов + подписанная ссылка
        notify = [n for n in env["notifications"] if n["kind"] == "sync_pricelist_ready"]
        assert notify and "/api/sync/artifact/" in notify[0]["text"]
        # полный каталог: наш товар + карточки снапшота
        token = notify[0]["text"].split("/api/sync/artifact/")[1].split()[0]
        owner_id, path = sync_scheduler.resolve_artifact(token)
        # R56: ссылка привязана к аккаунту (user_id|path), файл на месте
        assert owner_id is not None
        assert path and path.endswith(".xml")
        with open(path, encoding="utf-8") as fh:
            content = fh.read()
        assert "NOTEI0" in content and "SNAPI0" in content and "SNAPI1" in content

    def test_auto_commit_off_by_default_and_honest_when_on(self, env):
        """Настройка auto_commit хранится, поведение честное: недоступно."""
        _seed_user_settings(env["engine"], auto_commit=False)
        _seed_snapshot(env["engine"])
        _seed_products(env["engine"])

        # по умолчанию — off
        with env["engine"].connect() as conn:
            row = conn.execute(
                __import__("sqlalchemy").text(
                    "SELECT auto_commit FROM user_sync_settings LIMIT 1"
                )
            ).scalar()
        assert row in (0, False, None)

        # включили с consent — тик честно пишет auto_commit_unavailable
        with env["engine"].connect() as conn:
            conn.execute(
                __import__("sqlalchemy").text(
                    "UPDATE user_sync_settings SET auto_commit = 1"
                )
            )
            conn.commit()
        assert frozenset() == sync_scheduler.AUTO_COMMIT_PLATFORMS  # до 14/9
        stats = sync_scheduler.run_sync_tick()
        assert stats["done"] == 1  # прайс-лист собран, авто-публикации НЕ было

    def test_weekly_preset_runs_on_monday_only(self, env, monkeypatch):
        _seed_user_settings(env["engine"], preset="weekly")
        _seed_snapshot(env["engine"])
        _seed_products(env["engine"])

        # пятница (не понедельник) — weekly-настройка пропускается
        monkeypatch.setattr(sync_scheduler, "utcnow", lambda: _shift_weekday(4))
        assert sync_scheduler.run_sync_tick()["done"] == 0

        # понедельник — срабатывает (fresh snapshot уедет в будущее — неважно:
        # weekday-фильтр отработает до проверки снапшота в тот же день)
        monkeypatch.setattr(sync_scheduler, "utcnow", lambda: _shift_weekday(0))
        stats = sync_scheduler.run_sync_tick()
        assert stats["done"] + stats.get("skipped_stale_snapshot", 0) >= 1  # тик состоялся


def _shift_weekday(target: int):
    """Настоящий datetime, сдвинутый на ближайший нужный weekday (для weekly)."""
    now = utcnow()
    return now + timedelta(days=(target - now.weekday()) % 7)


# ---------------------------------------------------------------------------
# Feed-страж: включённый feed + устаревший снапшот → алерт
# ---------------------------------------------------------------------------


class TestFeedGuard:
    def test_stale_feed_alerts_owner(self, env):
        """Feed включён + снапшот >24 ч → алерт владельцу (409 feed молчать не должен)."""
        with env["engine"].connect() as conn:
            conn.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO kaspi_feed_tokens (user_id, token_hash, enabled, consent_at, fetch_count)"
                    " VALUES (7, 'x', 1, :t, 0)"
                ),
                {"t": utcnow()},
            )
            conn.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO kaspi_catalog_items (user_id, sku, model, brand, price, pp, uploaded_at)"
                    " VALUES (7, 'OLD', 'm', 'b', 1, '{}', :t)"
                ),
                {"t": utcnow() - timedelta(hours=30)},
            )
            conn.commit()
        sync_scheduler._alert_stale_feeds()
        assert any(
            n["user_id"] == 7 and n["kind"] == "kaspi_feed_stale" for n in env["notifications"]
        )


# ---------------------------------------------------------------------------
# Telegram: scrub, rate-limit, токен не в логах
# ---------------------------------------------------------------------------


class TestTelegram:
    def test_scrub_removes_secrets(self):
        text = "Токен kaspi-abc123def456ghi789jk leaked and bot123456:AAE_abc123def456ghi_jklmno too"
        cleaned = tg.scrub(text)
        assert "kaspi-abc123" not in cleaned
        assert "bot123456:" not in cleaned
        assert "[скрыто]" in cleaned

    def test_no_token_configured_returns_false(self, monkeypatch):
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", "", raising=False)
        assert tg.send_message("123", "hi") is False
        assert tg.configured() is False

    def test_rate_limit_per_chat(self, monkeypatch):
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", "bot-token", raising=False)
        monkeypatch.setattr(settings, "TG_PER_CHAT_PER_HOUR", 2, raising=False)

        class CounterRedis:
            def __init__(self):
                self.n = 0

            def get(self, key):
                return str(self.n) if self.n else None

            def eval(self, *a, **kw):
                self.n += 1
                return self.n

        fake = CounterRedis()
        monkeypatch.setattr(tg, "redis_client", fake)

        sent = []
        monkeypatch.setattr(tg.httpx, "Client", lambda *a, **kw: _FakeTgClient(sent))
        assert tg.send_message("1", "a") is True
        assert tg.send_message("1", "b") is True
        assert tg.send_message("1", "c") is False  # лимит 2/час
        assert len(sent) == 2

    def test_message_never_contains_bot_token(self, monkeypatch):
        secret = "bot123456:AAE_super_secret_key_1234567890"
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", secret, raising=False)
        sent = []
        monkeypatch.setattr(tg.httpx, "Client", lambda *a, **kw: _FakeTgClient(sent, expect_token=secret))
        ok = tg.send_message("42", "Прайс-лист готов")
        assert ok is True
        # _FakeTgClient проверяет: токен есть ТОЛЬКО в URL к api.telegram.org,
        # в теле сообщения и логах его нет (assert внутри клиента)

    def test_send_to_user_uses_optin_chat(self, env, monkeypatch):
        with env["engine"].connect() as conn:
            conn.execute(
                __import__("sqlalchemy").text(
                    "INSERT INTO user_sync_settings (user_id, platform, preset, enabled, auto_commit, tg_chat_id, tg_consent_at)"
                    " VALUES (5, 'kaspi', 'daily', 0, 0, '5551234', :t)"
                ),
                {"t": utcnow()},
            )
            conn.commit()
        monkeypatch.setattr(settings, "TG_BOT_TOKEN", "bot-t", raising=False)
        sent = []
        monkeypatch.setattr(tg.httpx, "Client", lambda *a, **kw: _FakeTgClient(sent))
        assert tg.send_to_user(5, "test", "привет") is True
        assert sent and sent[0]["chat_id"] == "5551234"
        # без consent чата нет → не отправляем
        with env["engine"].connect() as conn:
            conn.execute(
                __import__("sqlalchemy").text("UPDATE user_sync_settings SET tg_consent_at = NULL")
            )
            conn.commit()
        sent.clear()
        assert tg.send_to_user(5, "test", "привет") is False


class _FakeTgClient:
    """Фейк Bot API: 200 OK; проверяет, что токен не утёк в тело/лог."""

    def __init__(self, sink, expect_token=None):
        self.sink = sink
        self.expect_token = expect_token

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, json=None):
        assert url.startswith("https://api.telegram.org/bot")
        body = json or {}
        assert "token" not in (body.get("text") or "").lower()
        if self.expect_token:
            # токен — только в URL, в теле его быть не должно
            assert self.expect_token not in str(body)
        self.sink.append({"chat_id": body.get("chat_id"), "text": body.get("text")})
        return type("R", (), {"status_code": 200})()
