/* Конструктор карточки товара (Коммит 16) — обёртки /api/constructor/*.
 *
 * Два контура в одном модуле (как задумано продуктом):
 *  - ПУБЛИЧНЫЙ (аноним): площадки/категории/форма, сессия (≤3 карточек,
 *    TTL 24 ч), инлайн-валидация. credentials: 'omit' — аноним не таскает
 *    куку сессии (приватность как у демо-превью, Коммит 4).
 *  - АВТОРИЗОВАННЫЙ: CRUD карточек в аккаунте + валидация по id.
 *    credentials: 'include' + CSRF-заголовок на мутациях (client.js).
 *
 * Выгрузка карточек — существующий контур: exports.exportXlsxV2
 * (квота/formula-guard/macro-integrity внутри) — здесь не дублируется.
 *
 * Ошибки — конверт {error: {code, message}} (error_handler.py):
 * выбрасываем ConstructorApiError с code и Retry-After (429 RATE_LIMITED).
 */

import { API_URL, doFetch, extractErrorMessage, getHeaders } from './client';

export const CONSTRUCTOR_ERROR_CODES = [
  'RATE_LIMITED',
  'SESSION_EXPIRED',
  'CONSTRUCTOR_STORE_UNAVAILABLE',
  'VALIDATION_ERROR',
  'CLAIM_FAILED',
];

export class ConstructorApiError extends Error {
  constructor(message, { code = '', status = 0, retryAfter = null } = {}) {
    super(message);
    this.name = 'ConstructorApiError';
    this.code = code;
    this.status = status;
    this.retryAfter = retryAfter; // секунды (Retry-After у 429)
  }
}

/* fetch без кук (анонимный контур); конверт ошибки → ConstructorApiError */
async function anonFetch(url, options = {}) {
  let res;
  try {
    res = await fetch(url, { credentials: 'omit', ...options });
  } catch {
    throw new ConstructorApiError('Сеть недоступна — проверьте соединение', {
      code: 'CONSTRUCTOR_STORE_UNAVAILABLE',
      status: 0,
    });
  }
  if (res.ok) return res;
  throw await toError(res);
}

/* fetch с кукой + CSRF (авторизованный контур карточек) */
async function authFetch(url, options = {}) {
  let res;
  try {
    res = await doFetch(url, options);
  } catch {
    throw new ConstructorApiError('Сеть недоступна — проверьте соединение', { status: 0 });
  }
  if (res.ok) return res;
  throw await toError(res);
}

async function toError(res) {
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
  throw new ConstructorApiError(message || `Ошибка запроса (HTTP ${res.status})`, {
    code: code || (res.status === 429 ? 'RATE_LIMITED' : ''),
    status: res.status,
    retryAfter: Number.isFinite(retryAfter) ? retryAfter : null,
  });
}

const jsonHeaders = { 'Content-Type': 'application/json' };

export const constructorApi = {
  /* ---------- Публичный контур (аноним) ---------- */

  /** GET /platforms — площадки (disabled с reason) + лимиты анонимного режима */
  getPlatforms: async () => {
    const res = await anonFetch(`${API_URL}/constructor/platforms`);
    return res.json();
  },

  /** GET /categories?platform=&q=&limit= — категории для селектора с поиском */
  getCategories: async (platform, q = '', limit = 50) => {
    const params = new URLSearchParams({ platform, q, limit: String(limit) });
    const res = await anonFetch(`${API_URL}/constructor/categories?${params}`);
    return res.json();
  },

  /** GET /form?platform=&category= — канонические поля + атрибуты категории */
  getForm: async (platform, category) => {
    const params = new URLSearchParams({ platform, category });
    const res = await anonFetch(`${API_URL}/constructor/form?${params}`);
    return res.json();
  },

  /** POST /session — новая анонимная сессия (≤3 карточек, TTL 24 ч) */
  startSession: async (utm = null) => {
    // Коммит 16.1: utm-метки с SEO-страницы (?utm_source=seo&utm_campaign=…)
    // уходят в props события constructor_session_start на бэкенде.
    // Content-Type ставим только с телом: пустой POST с json-заголовком
    // FastAPI честно пытается разобрать как JSON (422 на пустоте).
    const res = await anonFetch(`${API_URL}/constructor/session`, {
      method: 'POST',
      ...(utm
        ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(utm) }
        : {}),
    });
    return res.json(); // 201 {token, cards, limits}
  },

  /** GET /session/{token} — карточки сессии (resume после перезагрузки) */
  getSession: async (token) => {
    const res = await anonFetch(`${API_URL}/constructor/session/${encodeURIComponent(token)}`);
    return res.json();
  },

  /** PUT /session/{token}/cards — autosave карточек сессии */
  saveSessionCards: async (token, cards) => {
    const res = await anonFetch(`${API_URL}/constructor/session/${encodeURIComponent(token)}/cards`, {
      method: 'PUT',
      headers: jsonHeaders,
      body: JSON.stringify({ cards }),
    });
    return res.json();
  },

  /** POST /validate — инлайн-валидация карточек (те же правила, что у экспорта) */
  validateCards: async (platform, cards) => {
    const res = await anonFetch(`${API_URL}/constructor/validate`, {
      method: 'POST',
      headers: jsonHeaders,
      body: JSON.stringify({ platform, cards }),
    });
    return res.json();
  },

  /** POST /session/{token}/claim — перенос карточек в аккаунт (после входа) */
  claimSession: async (token) => {
    const res = await authFetch(`${API_URL}/constructor/session/${encodeURIComponent(token)}/claim`, {
      method: 'POST',
      headers: getHeaders(),
    });
    return res.json();
  },

  /* ---------- Карточки авторизованного (аккаунт) ---------- */

  /** GET /cards?platform= — карточки аккаунта (товары конструктора) */
  listCards: async (platform = '') => {
    const q = platform ? `?platform=${encodeURIComponent(platform)}` : '';
    const res = await authFetch(`${API_URL}/constructor/cards${q}`, { headers: getHeaders() });
    return res.json();
  },

  /** POST /cards — создать карточку (name/price обязательны) */
  createCard: async (card) => {
    const res = await authFetch(`${API_URL}/constructor/cards`, {
      method: 'POST',
      headers: getHeaders(),
      body: JSON.stringify(card),
    });
    return res.json(); // 201
  },

  /** GET /cards/{id} — карточка (повторное открытие в конструкторе) */
  getCard: async (cardId) => {
    const res = await authFetch(`${API_URL}/constructor/cards/${cardId}`, { headers: getHeaders() });
    return res.json();
  },

  /** PATCH /cards/{id} — autosave черновика (частичный payload) */
  patchCard: async (cardId, patch) => {
    const res = await authFetch(`${API_URL}/constructor/cards/${cardId}`, {
      method: 'PATCH',
      headers: getHeaders(),
      body: JSON.stringify(patch),
    });
    return res.json();
  },

  /** DELETE /cards/{id} — удалить карточку */
  deleteCard: async (cardId) => {
    const res = await authFetch(`${API_URL}/constructor/cards/${cardId}`, {
      method: 'DELETE',
      headers: getHeaders(),
    });
    return res.status === 204;
  },

  /** POST /cards/validate — валидация сохранённых карточек по id */
  validateByIds: async (platform, ids) => {
    const res = await authFetch(`${API_URL}/constructor/cards/validate`, {
      method: 'POST',
      headers: getHeaders(),
      body: JSON.stringify({ platform, ids }),
    });
    return res.json();
  },
};
