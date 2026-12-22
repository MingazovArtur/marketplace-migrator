/* Uzum Seller Open API (Коммит 14, прод-бета) — обёртки /api/uzum-api/*.
 *
 * BYO-ключ пользователя: сохраняется с живой проверкой (GET /v1/shops),
 * хранится зашифрованным, наружу — маска «••••1234». Dry-run по
 * умолчанию: live-commit требует confirm_guards[] + явный consent.
 *
 * 404 UZUM_API_DISABLED (флаг выключен) → UI прячет карточки
 * (как kaspi.js): контур не обещает того, чего нет.
 *
 * Ошибки — конверт {error: {code, message}}:
 * UZUM_API_DISABLED / UZUM_API_KILLED / UZUM_TOKEN_MISSING /
 * UZUM_TOKEN_INVALID / UZUM_TOKEN_FORBIDDEN / UZUM_EDIT_DENIED /
 * UZUM_WRITE_GUARD / UZUM_WRITE_CONSENT_REQUIRED / UZUM_WRITE_BUSY /
 * UZUM_WRITE_STATE / UZUM_API_BUDGET / UZUM_API_DAILY /
 * UZUM_API_RATE_LIMITED / UZUM_API_CB / UZUM_API_UNAVAILABLE /
 * UZUM_SHOP_NOT_FOUND / UZUM_NOTHING_TO_ROLLBACK / QUOTA_EXCEEDED.
 */

import { API_URL, doFetch, extractErrorMessage, getAuthHeaders } from './client';

export const UZUM_ERROR_CODES = [
  'UZUM_API_DISABLED',
  'UZUM_API_KILLED',
  'UZUM_TOKEN_MISSING',
  'UZUM_TOKEN_INVALID',
  'UZUM_TOKEN_FORBIDDEN',
  'UZUM_EDIT_DENIED',
  'UZUM_WRITE_GUARD',
  'UZUM_WRITE_CONSENT_REQUIRED',
  'UZUM_WRITE_BUSY',
  'UZUM_WRITE_STATE',
  'UZUM_API_BUDGET',
  'UZUM_API_DAILY',
  'UZUM_API_RATE_LIMITED',
  'UZUM_API_CB',
  'UZUM_API_UNAVAILABLE',
  'UZUM_SHOP_NOT_FOUND',
  'UZUM_NOTHING_TO_ROLLBACK',
];

/* Шаблон тикета поддержки (ТЗ 14.5 feedback-loop): время+TZ, метод, URL
 * без ключа, статус, X-Request-Id, shopId — ключ НЕ включаем никогда. */
export function buildFeedbackTicket({ method, url, status, requestId, shopId }) {
  return [
    'Проблема с интеграцией Uzum API (бета)',
    `Время: ${new Date().toISOString()}`,
    `Метод: ${method || '—'}`,
    `URL: ${url || '—'} (без ключа)`,
    `Статус: ${status || '—'}`,
    `X-Request-Id: ${requestId || '—'}`,
    `shopId: ${shopId || '—'}`,
    'Что делали и что увидели:',
  ].join('\n');
}

async function request(url, options = {}, fallback = 'Uzum API: что-то пошло не так') {
  const res = await doFetch(url, { ...getAuthHeaders(), ...options });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return {
    ok: res.ok,
    status: res.status,
    data,
    error: res.ok ? null : extractErrorMessage(data, fallback),
  };
}

/* Ключ: сохранение (сервер проверит живым вызовом GET /v1/shops), маска, revoke */
export function saveApiKey(token) {
  return request(
    `${API_URL}/uzum-api/credentials`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    },
    'Не удалось сохранить ключ',
  );
}

export async function getApiKeyInfo() {
  const res = await request(`${API_URL}/uzum-api/credentials`, {}, 'Не удалось получить ключ');
  if (!res.ok && res.status === 404 && res.data?.error?.code === 'UZUM_API_DISABLED') {
    return { ok: true, disabled: true, data: { has_token: false } };
  }
  return res;
}

export function revokeApiKey() {
  return request(`${API_URL}/uzum-api/credentials`, { method: 'DELETE' }, 'Не удалось удалить ключ');
}

/* Чтения: магазины (кэш 24 ч) и каталог SKU для dry-run таблицы */
export function getShops() {
  return request(`${API_URL}/uzum-api/shops`, {}, 'Магазины недоступны');
}

export function getCatalog(shopId) {
  return request(
    `${API_URL}/uzum-api/catalog?shop_id=${encodeURIComponent(shopId)}`,
    {},
    'Каталог магазина недоступен',
  );
}

/* Самодиагностика (14.2): безопасная read-проверка ключа на проде */
export function runDiagnostics() {
  return request(`${API_URL}/uzum-api/diagnostics`, { method: 'POST' }, 'Диагностика не выполнена');
}

/* Write-контур: preview (dry-run) → commit → статус → retry → rollback → ops */
export function writePreview({ shopId, ops }) {
  return request(
    `${API_URL}/uzum-write/preview`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ shop_id: shopId, ops }),
    },
    'Предпросмотр не выполнен',
  );
}

export function writeCommit({ jobId, confirmGuards = [], consent = false }) {
  return request(
    `${API_URL}/uzum-write/commit`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId, confirm_guards: confirmGuards, consent }),
    },
    'Отправка не выполнена',
  );
}

export function writeJob(jobId) {
  return request(
    `${API_URL}/uzum-write/jobs/${encodeURIComponent(jobId)}`,
    {},
    'Задача не найдена',
  );
}

export function writeRetry(jobId) {
  return request(
    `${API_URL}/uzum-write/retry`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    },
    'Повтор не выполнен',
  );
}

export function writeRollback(jobId) {
  return request(
    `${API_URL}/uzum-write/rollback`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    },
    'Откат не выполнен',
  );
}

export function writeOps(skip = 0, limit = 50) {
  return request(`${API_URL}/uzum-write/ops?skip=${skip}&limit=${limit}`, {}, 'Аудит недоступен');
}

/* Админ-панель «Uzum API» (14.5): телеметрия + kill-switch */
export function adminUzumSummary() {
  return request(`${API_URL}/admin/uzum-api`, {}, 'Телеметрия Uzum недоступна');
}

export function adminUzumKillSwitch(enabled) {
  return request(
    `${API_URL}/admin/uzum-api/kill-switch`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    },
    'Не удалось переключить kill-switch',
  );
}
