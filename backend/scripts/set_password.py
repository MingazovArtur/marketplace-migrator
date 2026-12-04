"""Смена пароля пользователя (ops-скрипт).

Запуск (в контейнере backend):

    docker compose exec backend python scripts/set_password.py <username|email> <новый_пароль>

Ищет пользователя по username ИЛИ email, ставит новый bcrypt-хэш и
инкрементирует users.token_version — все ранее выданные access-токены
отзываются (core/auth.py: «Сессия отозвана: пароль был изменён»).

Почему НЕ через `docker compose exec db`: в БД лежит только bcrypt-хэш,
plaintext-пароль в users.hashed_password записывать нельзя — хэш обязан
считаться тем же bcrypt, что в приложении (core/auth.get_password_hash).
create_admin.py не подходит для смены: он отказывается работать, если
username уже занят.
"""

import os
import sys

# Добавляем путь к проекту
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import or_

from core.auth import get_password_hash
from database.models import User
from database.session import SessionLocal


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

        print("✅ Пароль обновлён")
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
    if len(sys.argv) != 3:
        print("Использование: python set_password.py <username|email> <новый_пароль>")
        print("Пример: python set_password.py admin новый-пароль-123")
        sys.exit(1)

    sys.exit(0 if set_password(sys.argv[1], sys.argv[2]) else 1)
