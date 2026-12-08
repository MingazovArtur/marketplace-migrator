"""
Скрипт для создания первого администратора
Запуск: docker compose exec backend python scripts/create_admin.py
"""

import os
import sys

# Добавляем путь к проекту
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import get_password_hash
from database.models import User
from database.session import SessionLocal


def create_admin(email: str, username: str, password: str):
    """Создаёт пользователя с ролью admin"""
    db = SessionLocal()
    try:
        # Проверяем, существует ли пользователь
        existing_user = db.query(User).filter(User.username == username).first()
        if existing_user:
            print(f"❌ Пользователь '{username}' уже существует")
            return False

        # Создаём администратора
        admin = User(
            email=email,
            username=username,
            hashed_password=get_password_hash(password),
            role="admin",
            is_active=True,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)

        print("✅ Администратор создан успешно!")
        print(f"   Email: {email}")
        print(f"   Username: {username}")
        print("   Role: admin")
        return True

    except Exception as e:
        db.rollback()
        print(f"❌ Ошибка: {e}")
        return False
    finally:
        db.close()


if __name__ == "__main__":
    # R56 (аудит 08.12): пароль из argv виден в `ps axuw` и истории shell —
    # как в scripts/set_password.py (R44/F5), просим через getpass.
    # Позиционный режим сохранён для автоматизации, но предупреждает.
    if len(sys.argv) == 4:
        email, username, password = sys.argv[1], sys.argv[2], sys.argv[3]
        print("⚠️  Пароль в командной строке виден в истории shell и `ps` — используйте интерактивный ввод")
    elif len(sys.argv) == 3:
        import getpass

        email, username = sys.argv[1], sys.argv[2]
        password = getpass.getpass("Пароль администратора: ")
        if not password:
            print("❌ Пустой пароль")
            sys.exit(1)
    else:
        print("Использование: python create_admin.py <email> <username> [password]")
        print("Без пароля — интерактивный ввод (getpass, рекомендуется)")
        print("Пример: python create_admin.py admin@example.com admin")
        sys.exit(1)

    create_admin(email, username, password)
