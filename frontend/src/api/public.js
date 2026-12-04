/* Публичный превью-контур (Коммит 4 «frontend flow S0–S3»).
 *
 * Обёртки над /api/public/* — анонимное демо своего файла:
 *   GET  /config                     — флаги/лимиты/площадки/гейт;
 *   GET  /sample?platform=           — эталонный XLSX (прямая ссылка);
 *   POST /preview                    — загрузка файла (≤5 МБ, ≤50 строк);
 *   GET  /preview/{token}            — payload повторно (resume после регистрации);
 *   POST /preview/{token}/target     — смена целевой площадки;
 *   POST /preview/{token}/columns    — маппинг колонок unknown-шаблона;
 *   POST /preview/{token}/claim      — перенос товаров в аккаунт (auth; Коммит 5);
 *   POST /event                      — beacon клиентских событий воронки.
 *
 * Отличия от доменных модулей (client.js):
 *  - credentials: 'omit' — аноним НЕ должен таскать куку сессии
 *    (бэкенд ответит без Set-Cookie; приватность «мы не связываем демо
 *    с вашим аккаунтом» — см. текст в UploadZone);
 *  - БЕЗ CSRF-заголовка: он нужен только cookie-мутациям, а куку мы
 *    не отправляем;
 *  - ошибки — конверт {error: {code, message, details}} (AppException),
 *    выбрасываем PublicApiError с code и Retry-After (429 RATE_LIMITED).
 */

import { API_URL, extractErrorMessage } from './client';

/* Коды ошибок контура (S1): маппятся в человекочитаемые тексты на уровне хука */
export const PUBLIC_ERROR_CODES = [
  'FILE_TOO_LARGE',
  'TOO_MANY_ROWS',
  'UNSUPPORTED_FORMAT',
  'PARSE_FAILED',
  'RATE_LIMITED',
  'SESSION_EXPIRED',
  'PUBLIC_STORE_UNAVAILABLE',
  'PUBLIC_DISABLED',
  'VALIDATION_ERROR',
];

export class PublicApiError extends Error {
  constructor(message, { code = '', status = 0, retryAfter = null } = {}) {
    super(message);
    this.name = 'PublicApiError';
    this.code = code;
    this.status = status;
    this.retryAfter = retryAfter; // секунды (заголовок Retry-After у 429)
  }
}

/* fetch без кук и без CSRF; конверт ошибки → PublicApiError */
async function publicFetch(url, options = {}) {
  let res;
  try {
    res = await fetch(url, { credentials: 'omit', ...options });
  } catch {
    /* сеть отвалилась посреди запроса — ведём себя как «хранилище недоступно» */
    throw new PublicApiError('Сеть недоступна — проверьте соединение', {
      code: 'PUBLIC_STORE_UNAVAILABLE',
      status: 0,
    });
  }

  if (res.ok) return res;

  let code = '';
  let message = '';
  try {
    const data = await res.json();
    message = extractErrorMessage(data, '');
    code = data?.error?.code || '';
  } catch {
    /* тело не JSON — остаёмся с пустым кодом */
  }
  const retryAfterHeader = res.headers.get('Retry-After');
  const retryAfter = retryAfterHeader ? Number(retryAfterHeader) : null;

  throw new PublicApiError(message || `Ошибка запроса (HTTP ${res.status})`, {
    code: code || (res.status === 429 ? 'RATE_LIMITED' : ''),
    status: res.status,
    retryAfter: Number.isFinite(retryAfter) ? retryAfter : null,
  });
}

export const publicApi = {
  /** GET /api/public/config — лимиты, площадки, гейт (S0: селектор площадок) */
  getConfig: async () => {
    const res = await publicFetch(`${API_URL}/public/config`);
    return res.json();
  },

  /** Прямая ссылка на эталонный sample (кнопка «Скачать пример») */
  sampleUrl: (platform) => `${API_URL}/public/sample?platform=${encodeURIComponent(platform)}`,

  /** POST /api/public/preview — S0 → S1/S2. FormData: file + target */
  uploadPreview: async (file, target) => {
    const form = new FormData();
    form.append('file', file);
    form.append('target', target);
    const res = await publicFetch(`${API_URL}/public/preview`, { method: 'POST', body: form });
    return res.json(); // 201 {token, payload}
  },

  /** GET /api/public/preview/{token} — resume: восстановить S2 по token */
  getPreview: async (token) => {
    const res = await publicFetch(`${API_URL}/public/preview/${encodeURIComponent(token)}`);
    return res.json();
  },

  /** POST /api/public/preview/{token}/target — смена цели, пересчёт сводки */
  changeTarget: async (token, target) => {
    const res = await publicFetch(`${API_URL}/public/preview/${encodeURIComponent(token)}/target`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ target }),
    });
    return res.json();
  },

  /** POST /api/public/preview/{token}/columns — маппинг unknown-шаблона */
  applyColumns: async (token, columnMap) => {
    const res = await publicFetch(
      `${API_URL}/public/preview/${encodeURIComponent(token)}/columns`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ column_map: columnMap }),
      },
    );
    return res.json();
  },

  /** POST /api/public/preview/{token}/claim — перенос товаров (Коммит 5).
   * Здесь credentials: 'include' — claim требует авторизацию по куке.
   * Форма (multipart не нужна) — обычный POST без тела. */
  claimPreview: async (token) => {
    const res = await fetch(`${API_URL}/public/preview/${encodeURIComponent(token)}/claim`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'X-CSRF-Token': document.cookie.match(/(?:^|;\s*)csrf_token=([^;]+)/)?.[1] || '' },
    });
    if (res.ok) return res.json();

    let code = '';
    let message = '';
    try {
      const data = await res.json();
      message = extractErrorMessage(data, '');
      code = data?.error?.code || '';
    } catch {
      /* not JSON */
    }
    throw new PublicApiError(message || `Не удалось перенести товары (HTTP ${res.status})`, {
      code,
      status: res.status,
    });
  },

  /** Beacon клиентского события (preview_view / gate_click / register_from_public).
   * sendBeacon не блокирует выгрузку страницы; fallback — fetch keepalive.
   * Падения молча проглатываются: метрика не должна ломать продукт
   * (зеркало fire-and-forget на бэкенде). */
  sendEvent: (event, { token = null, props = {} } = {}) => {
    const body = JSON.stringify({ event, token, props });
    const url = `${API_URL}/public/event`;
    try {
      if (typeof navigator.sendBeacon === 'function') {
        const blob = new Blob([body], { type: 'application/json' });
        if (navigator.sendBeacon(url, blob)) return;
      }
    } catch {
      /* fallthrough на fetch */
    }
    fetch(url, {
      method: 'POST',
      credentials: 'omit',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body,
    }).catch(() => {});
  },
};
