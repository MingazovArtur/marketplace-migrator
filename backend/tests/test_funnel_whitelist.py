"""Коммит 16.1 / Дельта 11.3: whitelist и псевдонимы воронки — юнит-гейты.

constructor_export (серверное, эмитится контуром экспорта) обязан
присутствовать в серверном whitelist-е: приёмилище событий
fire-and-forget, но имена фиксированы — опечатка в имени молча потеряет
метрику. pack_waitlist после Дельты 11.3 (M2) остаётся в КЛИЕНТСКОМ
whitelist-е только как временная легаси-полоса старого артефакта
(immutable-кэш ≤ 30 дней, скраб props до {utm_campaign} в
routers/public/_misc.py; удалить после 2027-01-08): основная запись —
серверный эмит из POST /api/public/waitlist. Тесты держат контракт имён
и псевдонимов (email_hash — без сырых PII).
"""

from services import funnel


def test_constructor_export_in_server_events():
    """Событие замыкания воронки «собрал → выгрузил» — серверное."""
    assert "constructor_export" in funnel.SERVER_EVENTS


def test_pack_waitlist_in_client_whitelist_legacy_lane():
    """Легаси-полоса (Дельта 11.3, M2): событие ещё в клиентском whitelist-е,
    пока браузеры держат immutable-копию артефакта Коммита 16.1 (слал email
    beacon-ом). Роутер скрабит props ДО записи — см. e2e
    test_legacy_beacon_scrubs_email_from_props. Удалить вместе со скрабом
    после 2027-01-08 (полный оборот кэша) — тогда тест инвертировать."""
    assert "pack_waitlist" in funnel.CLIENT_EVENT_WHITELIST


def test_hash_email_contract():
    """email_hash: 16 hex-символов, детерминизм, нормализация не нужна
    (роутер хеширует уже нормализованный адрес), сырой email не восстанавливается
    прямой подстановкой, и от hash_ip того же входа отличается."""
    h1 = funnel.hash_email("user@example.com")
    h2 = funnel.hash_email("user@example.com")
    assert h1 == h2  # детерминизм
    assert len(h1) == 16
    int(h1, 16)  # hex-строка
    assert "user@example.com" not in h1
    # префикс домена входа в соли: одна и та же строка, захешированная
    # как IP и как email, даёт разные псевдонимы (домены не сшиваются).
    # Сконструировать «перекрёстный» вход для hash_ip нельзя: get_client_ip
    # возвращает только валидные IP, строка «email:…» туда не попадает.
    assert funnel.hash_email("1.2.3.4") != funnel.hash_ip("1.2.3.4")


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
