"""Смена пароля пользователя (ops-скрипт).

Запуск (в контейнере backend):

    docker compose exec backend python scripts/set_password.py <username|email>

Пароль скрипт спросит скрыто (getpass — не попадает в историю shell и
`ps axuw`, R44/F5: раньше принимался вторым аргументом argv и был виден
в списке процессов и history весь срок жизни команды). Для неинтерактивных
скриптов — флаг --stdin:

    echo 'новый-пароль' | docker compose exec -T backend \
        python scripts/set_password.py admin --stdin

Ищет пользователя по username ИЛИ email, ставит новый bcrypt-хэш и
инкрементирует users.token_version — все ранее выданные access-токены
отзываются (core/auth.py: «Сессия отозвана: пароль был изменён»).

Почему НЕ через `docker compose exec db`: в БД лежит только bcrypt-хэш,
plaintext-пароль в users.hashed_password записывать нельзя — хэш обязан
считаться тем же bcrypt, что в приложении (core/auth.get_password_hash).
create_admin.py не подходит для смены: он отказывается работать, если
username уже занят.
"""

import getpass
import os
import sys

# Добавляем путь к проекту
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import or_

from core.auth import get_password_hash
from database.models import User
from database.session import SessionLocal


def _read_password() -> str:
    """R44 (F5): пароль — только getpass (tty) или stdin (pipe), не argv.

    argv виден в `ps axuw` и history весь срок жизни процесса.
    """
    if "--stdin" in sys.argv:
        line = sys.stdin.readline()
        if not line.strip():
            print("❌ --stdin: пароль не получен (пустой ввод)")
            sys.exit(1)
        return line.rstrip("\n")

    if not sys.stdin.isatty():
        print(
            "❌ Неинтерактивный запуск без --stdin запрещён.\n"
            "   Либо запустите с tty (getpass-ввод), либо передайте пароль пайпом:\n"
            "   echo 'пароль' | python scripts/set_password.py <login> --stdin"
        )
        sys.exit(1)

    pwd = getpass.getpass("Новый пароль: ")
    pwd2 = getpass.getpass("Ещё раз: ")
    if pwd != pwd2:
        print("❌ Пароли не совпадают")
        sys.exit(1)
    if not pwd:
        print("❌ Пустой пароль")
        sys.exit(1)
    return pwd


def set_password(login: str, new_password: str) -> bool:
    """Меняет пароль пользователя по username или email. True — успех."""
    db = SessionLocal()
    try:
        user = db.query(User).filter(or_(User.username == login, User.email == login)).first()
        if not user:
            print(f"❌ Пользователь '{login}' не найден (искали и по username, и по email)")
            return False

        user.hashed_password = get_password_hash(new_password)
        # +1 к версии сессий: ранее выданные access-токены перестают
        # совпадать и отзываются (см. core/auth.py, «В-1 постмортема»)
        user.token_version = (user.token_version or 0) + 1
        db.commit()

        # R54: смена пароля снимает per-account локдаун логина (R51-5,
        # 20 неудач / 15 мин). Иначе «восстановите пароль» из текста 429
        # не работало: после смены счётчик старых неудач ещё жил в Redis.
        # Ошибки Redis не роняют смену пароля — локдаун истечёт по TTL.
        try:
            from core.rate_limit import delete_counter
            from routers.auth import _login_fail_key

            delete_counter(_login_fail_key(user.username))
        except Exception as e:  # noqa: BLE001
            print(f"   ⚠️ Локдаун входа не снят (Redis недоступен?): {e}")

        print("✅ Пароль обновлен")
        print(f"   Username: {user.username}")
        print(f"   Email: {user.email}")
        print("   Прежние сессии отозваны (token_version +1)")
        return True

    except Exception as e:
        db.rollback()
        print(f"❌ Ошибка: {e}")
        return False
    finally:
        db.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--stdin"]
    if len(args) != 1 or "-h" in args or "--help" in args:
        print("Использование: python set_password.py <username|email> [--stdin]")
        print("  пароль спросит скрытый ввод (getpass); --stdin — прочитать из пайпа")
        print("Пример: python set_password.py admin")
        print("  echo 'новый-пароль' | python set_password.py admin --stdin")
        sys.exit(1)

    sys.exit(0 if set_password(args[0], _read_password()) else 1)
