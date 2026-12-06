"""Коммит 16.1: whitelist событий воронки — юнит-гейты.

constructor_export (серверное, эмитится контуром экспорта) и pack_waitlist
(клиентский beacon с формы /pricing) обязаны присутствовать в своих
whitelist-ах: приёмилище событий fire-and-forget, но имена фиксированы —
опечатка в имени молча потеряет метрику. Тест держит контракт имён.
"""

from services import funnel


def test_constructor_export_in_server_events():
    """Событие замыкания воронки «собрал → выгрузил» — серверное."""
    assert "constructor_export" in funnel.SERVER_EVENTS


def test_pack_waitlist_in_client_whitelist():
    """Спрос на платные паки (форма email на /pricing) — клиентский beacon."""
    assert "pack_waitlist" in funnel.CLIENT_EVENT_WHITELIST


def test_constructor_funnel_events_still_whitelisted():
    """События Коммита 16 не потерялись при расширении списков."""
    for name in (
        "constructor_session_start",
        "constructor_card_created",
        "constructor_claim_ok",
        "constructor_claim_fail",
    ):
        assert name in funnel.SERVER_EVENTS


def test_client_whitelist_still_small():
    """Анти-спам журнал: клиентский whitelist остаётся перечислимым
    (расширение — осознанное решение, а не накапливание)."""
    assert len(funnel.CLIENT_EVENT_WHITELIST) <= 10
