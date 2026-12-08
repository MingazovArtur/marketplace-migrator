"""
Модуль аутентификации: хэширование паролей (bcrypt) и JWT токены.

- get_current_user — неблокирующий AsyncSession + asyncpg;
- токен принимается из httpOnly-cookie ИЛИ из Authorization: Bearer
  (Bearer — для программных клиентов и тестов); для cookie-сессий
  включена защита от CSRF (double-submit: заголовок X-CSRF-Token == куке);
- R-35: токен содержит iat и jti; logout отзывает его по jti (блэклист
  в Redis, core/rate_limit.py), а деактивация пользователя (is_active=False)
  убивает уже выданные токены, не только новые логины;
- R-35: payload декодируется один раз на запрос — кэш в request.state
  (get_jwt_payload_cached), им пользуются SlowAPI key_func, ban_check и
  get_current_user.
"""

import asyncio
import logging
import secrets
from datetime import timedelta
from uuid import uuid4

import bcrypt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import ACCESS_TOKEN_EXPIRE_MINUTES, ALGORITHM, SECRET_KEY
from core.time import utcnow
from database.models import User
from database.session import get_async_db

logger = logging.getLogger(__name__)


security = HTTPBearer(auto_error=False)  # токен может прийти и из куки

# Имена кук: access_token — httpOnly (JS не читает), csrf_token — читается фронтендом
ACCESS_COOKIE = "access_token"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
# Стоимость bcrypt (R56): закреплена явно, дефолт библиотеки не предполагается
BCRYPT_ROUNDS = 12


def get_password_hash(password: str) -> str:
    """Хэширует пароль с использованием bcrypt (с безопасным обрезанием до 72 байт).

    R56 (аудит 08.12): rounds закреплён явно (12) — иначе смена библиотечного
    дефолта в будущей версии bcrypt молча меняла бы стоимость хэширования.
    """
    pwd_bytes = password.encode("utf-8")
    if len(pwd_bytes) > 72:
        pwd_bytes = pwd_bytes[:72]

    salt = bcrypt.gensalt(rounds=BCRYPT_ROUNDS)
    hashed = bcrypt.hashpw(pwd_bytes, salt)
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Проверяет соответствие пароля хэшу"""
    pwd_bytes = plain_password.encode("utf-8")
    if len(pwd_bytes) > 72:
        pwd_bytes = pwd_bytes[:72]

    return bcrypt.checkpw(pwd_bytes, hashed_password.encode("utf-8"))


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    """Создаёт JWT токен.

    R-35: добавлены iat (время выдачи) и jti (уникальный id токена).
    jti — основа отзыва: logout кладёт его в Redis-блэклист на остаток
    жизни токена (revoke_token в core/rate_limit.py), get_current_user
    проверяет блэклист для каждого токена с jti.
    """
    to_encode = data.copy()
    now = utcnow()
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)

    to_encode.update({"exp": expire, "iat": now, "jti": uuid4().hex})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str) -> dict | None:
    """Декодирует JWT токен (алгоритм фиксирован — algorithm confusion исключён)."""
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None
    except Exception:
        return None


def get_jwt_payload_cached(request: Request, token: str | None = None) -> dict | None:
    """JWT-payload запроса с кэшем в request.state (R-35).

    Раньше один и тот же токен декодировался до трёх раз за запрос:
    ban_check middleware, key_func rate-limiter'а и get_current_user.
    Теперь первый вызов декодирует и кладёт payload в request.state,
    повторные — берут готовый (HMAC-декод дешёвый, но лишний — лишний).

    Кэш ключуется строкой токена: get_current_user может взять токен
    не из Authorization (httpOnly-cookie) — тогда кэш просто не совпадёт
    и токен декодируется штатно.

    R56 (аудит 08.12): при token=None теперь проверяется и httpOnly-cookie
    access_token. Раньше cookie-сессии (весь браузерный контур) не
    идентифицировались: rate-limiter считал их по IP (офис за NAT — один
    бакет), а бан user:{id} из админки на них не действовал.
    """
    if token is None:
        auth_header = request.headers.get("authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header.split(" ", 1)[1]
        else:
            token = request.cookies.get(ACCESS_COOKIE)
            if not token:
                return None
    cached_payload = getattr(request.state, "jwt_payload", None)
    if cached_payload is not None and getattr(request.state, "jwt_token", None) == token:
        return cached_payload
    payload = decode_token(token)
    if payload is not None:
        request.state.jwt_token = token
        request.state.jwt_payload = payload
    return payload


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
    db: AsyncSession = Depends(get_async_db),
) -> User:
    # 1) Токен: Authorization: Bearer ... (программные клиенты) или httpOnly-cookie
    token = credentials.credentials if credentials else request.cookies.get(ACCESS_COOKIE)
    cookie_auth = credentials is None  # авторизация через куку → нужна CSRF-защита

    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Не авторизован",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 2) CSRF (double-submit cookie): только для cookie-авторизации и только
    #    для изменяющих методов — Bearer-токен злоумышленник с чужого сайта
    #    подставить не может (не читается), а куку браузер шлёт сам.
    #    Сравнение — secrets.compare_digest (R-35): без branch на
    #    расхождении, страховка от timing-атаки.
    if cookie_auth and request.method not in SAFE_METHODS:
        csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
        csrf_header = request.headers.get(CSRF_HEADER, "")
        if not csrf_cookie or not secrets.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF-проверка не пройдена",
            )

    payload = get_jwt_payload_cached(request, token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный или просроченный токен",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # R-35 (К-3): отзыв токена по jti (logout). Для токенов без jti
    # (выданных до R-35) проверки нет — они доживают до exp. Синхронный
    # redis-клиент уводим в threadpool, чтобы не блокировать event loop.
    # С-1 (постмортем 03.12): Redis недоступен → fail-open с warning'ом
    # (как ban_check в main.py, review-30 K-4): недоступность кэша не должна
    # ронять все авторизованные запросы; блэклист — эвристика поверх
    # самодостаточного JWT, а не источник истины.
    jti = payload.get("jti")
    if jti is not None:
        from core.rate_limit import is_token_revoked

        try:
            revoked = await asyncio.to_thread(is_token_revoked, jti)
        except Exception as e:
            logger.warning(f"get_current_user: jti-блэклист недоступен (Redis): {e}")
            revoked = False
        if revoked:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Токен отозван",
                headers={"WWW-Authenticate": "Bearer"},
            )

    # JWT подтверждения email (type=verify, TTL 24h) — не access-токен:
    # не даём использовать его как сессионный (review-30). Сам эндпоинт
    # /verify-email тип проверяет, здесь закрываем «боковой» вход через API.
    if payload.get("type") == "verify":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный тип токена",
            headers={"WWW-Authenticate": "Bearer"},
        )

    sub = payload.get("sub")
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный токен: отсутствует sub",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        user_id = int(sub)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Недействительный токен: некорректный sub",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    stmt = select(User).where(User.id == user_id)
    res = await db.execute(stmt)
    user = res.scalars().first()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Пользователь не найден",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # R-35 (К-3): деактивация пользователя (is_active=False) убивает и уже
    # выданные токены, а не только новые логины: access-токен живёт 24 часа,
    # и раньше деактивированная сессия продолжала работать до конца суток.
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Аккаунт деактивирован",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # В-1 (постмортем 03.12): версия сессий. Login кладёт в JWT claim "ver"
    # (текущее users.token_version), смена пароля инкрементирует колонку —
    # и все ранее выданные токены перестают совпадать с версией. Токены
    # без claim (выданные до этого раунда) трактуются как версия 0:
    # для действующих пользователей (token_version=0) они остаются валидными
    # до первой смены пароля, после — отзываются вместе с остальными.
    token_ver = payload.get("ver", 0)
    user_ver = user.token_version if user.token_version is not None else 0
    if token_ver != user_ver:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Сессия отозвана: пароль был изменён",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


async def get_current_admin_user(current_user: User = Depends(get_current_user)) -> User:
    """
    Dependency для проверки роли администратора.
    Вызывает get_current_user, затем проверяет роль.
    """
    if current_user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Доступ запрещен. Требуются права администратора.",
        )
    return current_user
