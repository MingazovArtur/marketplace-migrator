"""R55: человекочитательные ошибки загрузки спеков (инцидент 07.12).

Пользователь ввёл неверный Client ID — Ozon ответил 403/401, а модалка
загрузки спеков показала сырой текст httpx:

    Ошибка при запросе https://api-seller.ozon.ru/v1/description-category/tree:
    401 Unauthorized

Причина в тексте не видна вообще (какой ключ? где проверить?), URL и
английский статус — тем более. Один и тот же httpx.HTTPStatusError
поднимают все три загрузчика (ozon/yandex/wildberries), поэтому перевод
«статус → внятное действие» живёт в одном месте и используется задачей
refresh_specs_task для message/error_details/реестра мониторинга.
"""

import httpx

from core.platforms import PLATFORM_CONFIG

# Подсказка «где взять ключ» по площадке (коротко, для текста ошибки)
_KEY_HINT = {
    "ozon": (
        "проверьте Client ID и API-ключ в кабинете Ozon "
        "(Настройки → API-ключи) и повторите загрузку"
    ),
    "yandex": (
        "проверьте OAuth-токен и номер кабинета в кабинете партнёра "
        "Яндекс Маркета и повторите загрузку"
    ),
    "wildberries": (
        "проверьте API-токен в кабинете Wildberries "
        "(Настройки → Доступ к API) и повторите загрузку"
    ),
}


def _platform_label(platform: str) -> str:
    return PLATFORM_CONFIG.get(platform, {}).get("name") or platform


def humanize_specs_error(platform: str, exc: Exception) -> str:
    """Переводит исключение загрузчика спеков в сообщение для пользователя.

    Правила:
    - ValueError возвращаем как есть — это уже внятные тексты валидации
      (формат ключа Ozon 'CLIENT_ID:API_KEY' и т.п., см. _parse_ozon_key);
    - httpx.HTTPStatusError 401/403 → «ключ не подошёл» + где проверить;
    - 404/429/5xx → короткая причина + «попробуйте позже»;
    - сетевые таймауты/обрывы → «не удалось соединиться»;
    - всё остальное → «внутренняя ошибка» с типом исключения (без стека
      и без сырых URL — исходный текст остаётся в логах воркера).
    """
    label = _platform_label(platform)
    hint = _KEY_HINT.get(platform, "проверьте ключи доступа к API площадки")
    # не .capitalize() — он ломает регистр остальных слов (Ozon → ozon)
    hint_sentence = hint[0].upper() + hint[1:] if hint else hint

    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return (
                f"{label} отклонил ключ доступа ({code}): неверный ключ или "
                f"у него нет прав. {hint_sentence}"
            )
        if code == 404:
            return (
                f"{label} ответил «не найдено» (404): метод API изменился. "
                "Обновите приложение или сообщите в поддержку"
            )
        if code == 429:
            return (
                f"{label} ограничил частоту запросов (429): подождите несколько "
                "минут и запустите загрузку снова"
            )
        if code >= 500:
            return (
                f"API {label} временно недоступен ({code}): подождите немного "
                "и запустите загрузку снова"
            )
        return f"Ошибка API {label} ({code}): {hint}"

    if isinstance(exc, (httpx.TransportError, httpx.TimeoutException, OSError)):
        return (
            f"Не удалось соединиться с API {label}: проверьте подключение "
            "к интернету и запустите загрузку снова"
        )

    if isinstance(exc, ValueError):
        return str(exc)

    return f"Внутренняя ошибка загрузки спеков {label}: {type(exc).__name__}"
