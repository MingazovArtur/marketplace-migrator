"""
Purge листа ожидания паков (Дельта 11.3, находка M2) — исполнение
retention/purge-политики из docs/engineering.md §19 и публичной политики
/privacy (п. 4 «Сроки хранения», п. 6 «Права пользователя»).

Два режима (взаимоисключающие):
  --email a@b.ru        удаление по запросу пользователя (152-ФЗ: блокирование/
                        удаление по обращению, срок ответа — как в политике);
  --retention-months N  плановая чистка: подписки старше N месяцев
                        (по умолчанию 12 — как в политике /privacy).

  --dry-run             только показать, что будет удалено (без записи).

Запуск (прод-контейнер):
  docker compose exec backend python scripts/purge_waitlist.py --email a@b.ru
  docker compose exec backend python scripts/purge_waitlist.py --retention-months 12
"""

import argparse
import os
import sys
from datetime import timedelta

# Добавляем путь к проекту
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.time import utcnow  # noqa: E402
from database.models import WaitlistSignup  # noqa: E402
from database.session import SessionLocal  # noqa: E402


def _find_by_email(email: str) -> list[WaitlistSignup]:
    normalized = (email or "").strip().lower()[:254]
    with SessionLocal() as db:
        return db.query(WaitlistSignup).filter(WaitlistSignup.email == normalized).all()


def _find_stale(months: int) -> list[WaitlistSignup]:
    cutoff = utcnow() - timedelta(days=30 * months)
    with SessionLocal() as db:
        return (
            db.query(WaitlistSignup)
            .filter(WaitlistSignup.created_at < cutoff)
            .order_by(WaitlistSignup.created_at)
            .all()
        )


def _effective_months(cli_value: int | None) -> int:
    """Коммит 15.1: без --retention-months берём политику из настроек
    (WAITLIST_RETENTION_MONTHS, дефолт 12) — CLI и задача beat работают
    с одним числом, а не с двумя копиями магической константы."""
    from core.config import settings

    return cli_value if cli_value is not None else settings.WAITLIST_RETENTION_MONTHS


def main() -> int:
    parser = argparse.ArgumentParser(description="Purge waitlist_signups (152-ФЗ)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--email", help="удалить подписку по точному адресу (запрос пользователя)")
    group.add_argument(
        "--retention-months",
        type=int,
        metavar="N",
        help="удалить подписки старше N месяцев (по умолчанию — "
        "WAITLIST_RETENTION_MONTHS из настроек, 12)",
    )
    parser.add_argument("--dry-run", action="store_true", help="только показать, не удалять")
    args = parser.parse_args()

    if args.retention_months is not None and args.retention_months < 1:
        parser.error("--retention-months: минимум 1")

    # Режим по умолчанию (без аргументов) — плановая чистка по политике:
    # тот же вызов, что у задачи beat tasks.purge_waitlist (03:20 MSK).
    months = _effective_months(args.retention_months)

    if args.email:
        rows = _find_by_email(args.email)
        what = f"по запросу ({args.email!r})"
    else:
        rows = _find_stale(months)
        what = f"старше {months} мес. (политика: {months})"

    if not rows:
        print(f"Ничего не найдено {what}")
        return 0

    for r in rows:
        print(f"  {r.email}  consent_at={r.consent_at}  utm={r.utm}")

    if args.dry_run:
        print(f"DRY-RUN: удалено бы строк: {len(rows)}")
        return 0

    from services.waitlist import purge_by_email, purge_stale

    deleted = purge_by_email(args.email) if args.email else purge_stale(months)

    print(f"Удалено строк: {deleted}")
    # В журнал операций (FileOperationLog) не пишем: там действия
    # авторизованных пользователей над своими товарами, а purge —
    # инфраструктурная операция; след операции — этот вывод в логи контейнера.
    return 0 if deleted == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
