"""Юнит-тесты хранилища токенов Kaspi (MultiFernet) и кэша спеков (Коммит 12).

Инварианты:
  - токен шифруется (в БД нет открытого текста), расшифровывается обратно;
  - ротация: старым ключом шифровали — новым расшифровываем (MultiFernet);
  - наружу — только маска; токен не возвращается и не логируется;
  - флаг выключен → токен «как бы отсутствует» (get_active_token = None);
  - кэш спеков: 24 ч, инвалидация по user_id.
"""

import logging

import pytest
from cryptography.fernet import Fernet

from core.config import settings
from core.exceptions import AppException
from services import kaspi_credentials

KEY_OLD = Fernet.generate_key().decode()
KEY_NEW = Fernet.generate_key().decode()


@pytest.fixture()
def keys(monkeypatch):
    monkeypatch.setattr(settings, "KASPI_TOKEN_ENC_KEY", KEY_NEW, raising=False)
    monkeypatch.setattr(settings, "KASPI_TOKEN_ENC_KEYS", f"{KEY_NEW},{KEY_OLD}", raising=False)


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(settings, "KASPI_API_ENABLED", True, raising=False)


class TestVault:
    def test_encrypt_decrypt_roundtrip(self, keys):
        token = "kaspi-partner-token-abc123"
        enc = kaspi_credentials.encrypt_token(token)
        assert enc.startswith("mf1:")
        assert token not in enc  # нет открытого текста
        assert kaspi_credentials.decrypt_token(enc) == token

    def test_rotation_old_key_records_still_decryptable(self, keys):
        """Запись, зашифрованная СТАРЫМ ключом, читается после ротации."""
        old_enc = "mf1:" + Fernet(KEY_OLD.encode()).encrypt(b"old-token-xyz").decode()
        assert kaspi_credentials.decrypt_token(old_enc) == "old-token-xyz"

    def test_new_records_use_first_key(self, keys, monkeypatch):
        """Новые записи шифруются ДЕЙСТВУЮЩИМ (первым) ключом."""
        enc = kaspi_credentials.encrypt_token("fresh")
        # Расшифровка только действующим ключом обязана работать
        only_new = kaspi_credentials._load_keys()[:1]
        from cryptography.fernet import MultiFernet

        plain = MultiFernet([Fernet(k) for k in only_new]).decrypt(
            enc[len("mf1:") :].encode()
        )
        assert plain.decode() == "fresh"

    def test_no_keys_configured_is_refused(self, monkeypatch):
        monkeypatch.setattr(settings, "KASPI_TOKEN_ENC_KEY", "", raising=False)
        monkeypatch.setattr(settings, "KASPI_TOKEN_ENC_KEYS", "", raising=False)
        with pytest.raises(AppException) as e:
            kaspi_credentials.encrypt_token("t")
        assert e.value.error_code == "KASPI_VAULT_UNCONFIGURED"

    def test_mask_hides_token(self):
        assert kaspi_credentials.mask_token("abcdef1234") == "••••1234"
        assert kaspi_credentials.mask_token("short") == "••••hort"
        assert "short" not in kaspi_credentials.mask_token("short").replace("hort", "")

    def test_bad_ciphertext_raises_loudly(self, keys):
        with pytest.raises(ValueError):
            kaspi_credentials.decrypt_token("mf1:not-a-fernet-token")

    def test_crud_save_get_revoke_info(self, keys, enabled, tmp_path, monkeypatch):
        """Полный цикл по SQLite: save → info (маска) → revoke → нет токена."""
        import sqlalchemy as sa

        db_path = tmp_path / "vault.db"
        engine = sa.create_engine(f"sqlite:///{db_path}")
        from database.models import Base

        Base.metadata.create_all(engine)
        # vault импортировал SessionLocal по имени — патчим его ссылку
        monkeypatch.setattr(kaspi_credentials, "SessionLocal", sa.orm.sessionmaker(bind=engine))

        token = "partner-token-XYZ999"
        info = kaspi_credentials.save_credential(42, token, check_ok=True)
        assert info["has_token"] is True
        assert info["masked_last4"].endswith("Z999")

        # в БД нет открытого текста
        with engine.connect() as conn:
            rows = conn.execute(sa.text("SELECT token_enc FROM kaspi_credentials")).fetchall()
        assert all(token not in r[0] for r in rows)

        # наружу токен не выходит
        pub = kaspi_credentials.credential_info(42)
        assert pub["has_token"] is True
        assert token not in str(pub)

        # get_active_token расшифровывает (флаг включен)
        assert kaspi_credentials.get_active_token(42) == token

        # повторный save отзывает старый и создаёт новый (один действующий)
        kaspi_credentials.save_credential(42, "partner-token-QQQ777", check_ok=True)
        assert kaspi_credentials.get_active_token(42) == "partner-token-QQQ777"
        with engine.connect() as conn:
            active = conn.execute(
                sa.text(
                    "SELECT COUNT(*) FROM kaspi_credentials WHERE revoked_at IS NULL"
                )
            ).scalar()
        assert active == 1

        # revoke → токена нет, история осталась
        assert kaspi_credentials.revoke_credential(42) is True
        assert kaspi_credentials.get_active_token(42) is None
        with engine.connect() as conn:
            count = conn.execute(
                sa.text("SELECT COUNT(*) FROM kaspi_credentials")
            ).scalar()
        assert count == 2  # строки не удалены — аудит

    def test_token_not_in_logs(self, keys, enabled, caplog):
        with caplog.at_level(logging.DEBUG, logger="services.kaspi_credentials"):
            kaspi_credentials.mask_token("SECRET-4321")
        assert "SECRET" not in caplog.text


class TestSpecsCache:
    def test_cache_key_per_user_and_invalidate(self, monkeypatch):
        from services import kaspi_specs

        store = {}

        class MiniRedis:
            def get(self, key):
                return store.get(key)

            def set(self, key, value, ex=None):
                store[key] = value

            def scan_iter(self, match=None, count=None):
                import fnmatch

                for k in list(store):
                    if fnmatch.fnmatch(k, match):
                        yield k

            def delete(self, *keys):
                for k in keys:
                    store.pop(k, None)

        monkeypatch.setattr(kaspi_specs, "redis_client", MiniRedis())
        # прямой доступ к приватным хелперам: кэш кладётся/читается/сбрасывается
        key = kaspi_specs._k(7, "categories")
        kaspi_specs._store(key, [{"code": "Master - X"}])
        assert kaspi_specs._cached(key) == [{"code": "Master - X"}]
        # другой пользователь — свой ключ
        assert kaspi_specs._cached(kaspi_specs._k(8, "categories")) is None
        # инвалидация чистит только своего пользователя
        kaspi_specs._store(kaspi_specs._k(8, "categories"), [])
        kaspi_specs.invalidate(7)
        assert kaspi_specs._cached(key) is None
        assert kaspi_specs._cached(kaspi_specs._k(8, "categories")) == []

    def test_category_exists(self, monkeypatch):
        from services import kaspi_specs

        calls = []

        def _fake_categories(user_id, token):
            calls.append(user_id)
            return [{"code": "Master - Exercise notebooks", "title": "Тетради"}]

        monkeypatch.setattr(kaspi_specs, "get_categories", _fake_categories)
        assert kaspi_specs.category_exists(1, "t", "Master - Exercise notebooks") is True
        assert kaspi_specs.category_exists(1, "t", "Master - Unknown") is False
