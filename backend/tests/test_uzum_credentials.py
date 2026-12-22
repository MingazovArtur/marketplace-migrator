"""Юнит-тесты хранилища ключей Uzum (Коммит 14) + общего token_vault.

Инварианты: шифрование MultiFernet (mf1:), маска вместо ключа, статусная
машина (active/paused/edit_denied/revoked), consent идемпотентен, гейт
флага (выключен → ключа «нет»), кэши чистятся при смене/отзыве.
"""

import pytest
from cryptography.fernet import Fernet

from core.config import settings
from core.exceptions import AppException
from services import token_vault, uzum_credentials
from services.uzum_credentials import (
    STATUS_ACTIVE,
    STATUS_EDIT_DENIED,
    STATUS_REVOKED,
)


@pytest.fixture(autouse=True, scope="module")
def _tables():
    from database.models import UzumCredential
    from database.session import engine

    UzumCredential.__table__.drop(engine, checkfirst=True)
    UzumCredential.__table__.create(engine, checkfirst=True)
    yield


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(settings, "UZUM_API_ENABLED", True, raising=False)
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "UZUM_TOKEN_ENC_KEY", key, raising=False)
    monkeypatch.setattr(settings, "UZUM_TOKEN_ENC_KEYS", "", raising=False)


@pytest.fixture()
def fake_redis(monkeypatch):
    from tests.test_uzum_api_client import FakeRedis

    fake = FakeRedis()
    import services.uzum_credentials as creds

    monkeypatch.setattr("core.redis_client.redis_client", fake)
    # _purge_caches импортирует клиент Redis лениво — патчим точку входа
    monkeypatch.setattr(creds, "_purge_caches", lambda uid: None)
    return fake


class TestTokenVault:
    def test_roundtrip_and_prefix(self):
        key = Fernet.generate_key()
        enc = token_vault.encrypt("uzum-key-42", [key])
        assert enc.startswith("mf1:")
        assert token_vault.decrypt(enc, [key]) == "uzum-key-42"

    def test_rotation_decrypt_with_old_key(self):
        old, new = Fernet.generate_key(), Fernet.generate_key()
        enc = token_vault.encrypt("secret", [old])
        # ротация: новый первым (шифрует), старый в списке (расшифровывает)
        assert token_vault.decrypt(enc, [new, old]) == "secret"

    def test_wrong_key_raises(self):
        enc = token_vault.encrypt("secret", [Fernet.generate_key()])
        with pytest.raises(ValueError):
            token_vault.decrypt(enc, [Fernet.generate_key()])

    def test_no_keys_raises(self):
        with pytest.raises(ValueError):
            token_vault.encrypt("x", [])
        with pytest.raises(ValueError):
            token_vault.decrypt("mf1:zzz", [])

    def test_mask(self):
        assert token_vault.mask_token("abcd1234") == "••••1234"
        assert token_vault.mask_token("") == "••••"


class TestCredentials:
    def test_save_and_info_masked(self, fake_redis):
        info = uzum_credentials.save_credential(7, "uzum-secret-key-9999")
        assert info["has_token"] is True
        assert info["masked_last4"] == "••••9999"
        assert "secret" not in str(info)

        row = uzum_credentials.get_credential(7)
        assert row.token_enc.startswith("mf1:")  # НЕ открытый текст
        assert "uzum-secret-key-9999" not in row.token_enc
        assert uzum_credentials.get_active_token(7) == "uzum-secret-key-9999"

    def test_flag_off_hides_token(self, monkeypatch):
        uzum_credentials.save_credential(8, "key-12345678")
        monkeypatch.setattr(settings, "UZUM_API_ENABLED", False, raising=False)
        assert uzum_credentials.get_active_token(8) is None

    def test_revoke(self, fake_redis):
        uzum_credentials.save_credential(9, "key-abcdefgh")
        assert uzum_credentials.revoke_credential(9) is True
        assert uzum_credentials.get_active_token(9) is None
        assert uzum_credentials.credential_info(9)["has_token"] is False
        assert uzum_credentials.revoke_credential(9) is False  # уже отозван

    def test_status_machine(self, fake_redis):
        uzum_credentials.save_credential(10, "key-status-01")
        uzum_credentials.set_status(10, STATUS_EDIT_DENIED)
        # edit_denied: чтение доступно, запись остановит write-контур
        assert uzum_credentials.get_active_token(10) == "key-status-01"
        assert uzum_credentials.get_credential(10).status == STATUS_EDIT_DENIED
        # повторное сохранение нового ключа сбрасывает статус
        uzum_credentials.save_credential(10, "key-status-02")
        assert uzum_credentials.get_credential(10).status == STATUS_ACTIVE

    def test_consent_idempotent(self, fake_redis):
        uzum_credentials.save_credential(11, "key-consent-1")
        first = uzum_credentials.accept_consent(11)
        second = uzum_credentials.accept_consent(11)
        assert first == second  # повторный commit consent не перезаписывает
        assert uzum_credentials.credential_info(11)["consent_required"] is False

    def test_unconfigured_vault_503(self, monkeypatch):
        monkeypatch.setattr(settings, "UZUM_TOKEN_ENC_KEY", "", raising=False)
        monkeypatch.setattr(settings, "UZUM_TOKEN_ENC_KEYS", "", raising=False)
        with pytest.raises(AppException) as e:
            uzum_credentials.encrypt_token("x")
        assert e.value.status_code == 503
        assert e.value.error_code == "UZUM_VAULT_UNCONFIGURED"

    def test_revoked_via_status_not_listed(self, fake_redis):
        uzum_credentials.save_credential(12, "key-revoked-1")
        uzum_credentials.set_status(12, STATUS_REVOKED)
        assert uzum_credentials.get_active_credential(12) is None
