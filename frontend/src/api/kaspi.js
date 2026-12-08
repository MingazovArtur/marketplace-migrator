/* Kaspi файловая полоса (Коммит 11) — обёртки /api/kaspi/*.
 *
 * Полоса честная: прайс-лист обновляет СУЩЕСТВУЮЩИЕ карточки продавца
 * (снапшот каталога из кабинета); новые карточки создаются в кабинете
 * (ZIP-шаблоны) — API-создание появится в Коммитах 12/13.
 *
 * Ошибки — конверт {error: {code, message}} (error_handler.py):
 * KASPI_LANE_ERROR / KASPI_DELIST_GUARD / QUOTA_EXCEEDED /
 * KASPI_STORE_UNAVAILABLE / NOT_FOUND. Delist-guard (409) — не «ошибка»,
 * а осознанное ветвление UI (баннер + чекбокс/merge), поэтому confirm
 * возвращает ответ как есть, а фронт смотрит status.
 */

import { API_URL, doFetch, extractErrorMessage, getAuthHeaders } from './client';

export const KASPI_ERROR_CODES = [
  'KASPI_LANE_ERROR',
  'KASPI_DELIST_GUARD',
  'QUOTA_EXCEEDED',
  'KASPI_STORE_UNAVAILABLE',
  'NOT_FOUND',
];

async function request(url, options = {}, fallback = 'Kaspi: что-то пошло не так') {
  const res = await doFetch(url, { ...getAuthHeaders(), ...options });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data, error: res.ok ? null : extractErrorMessage(data, fallback) };
}

/* Снапшот каталога: Excel-прайс-лист, выгруженный из кабинета Kaspi */
export async function uploadCatalog(file) {
  const body = new FormData();
  body.append('file', file);
  // Content-Type для FormData выставит сам fetch (boundary)
  const res = await doFetch(`${API_URL}/kaspi/catalog/upload`, {
    method: 'POST',
    credentials: 'include',
    body,
  });
  const data = await res.json().catch(() => null);
  return { ok: res.ok, status: res.status, data, error: res.ok ? null : extractErrorMessage(data, 'Не удалось загрузить снапшот') };
}

export async function getCatalog() {
  return request(`${API_URL}/kaspi/catalog`, {}, 'Не удалось получить каталог');
}

/* Матчинг товаров к карточкам снапшота (пороги приходят в ответе) */
export async function matchProducts(productIds) {
  return request(
    `${API_URL}/kaspi/match`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ product_ids: productIds }),
    },
    'Матчинг не выполнен',
  );
}

/* Постановка прайс-листа в очередь — ответ = предпросмотр */
export async function queuePricelist({ productIds, warehouses, preorderDays = null, company = '', merchantid = '' }) {
  return request(
    `${API_URL}/kaspi/queue`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        product_ids: productIds,
        warehouses,
        preorder_days: preorderDays,
        company,
        merchantid,
      }),
    },
    'Не удалось поставить прайс-лист в очередь',
  );
}

export async function getJob(jobId) {
  return request(`${API_URL}/kaspi/jobs/${encodeURIComponent(jobId)}`, {}, 'Задача не найдена');
}

/* Подтверждение: delist-guard (409) возвращаем как есть — UI ветвляется */
export async function confirmJob({ jobId, requireFullCatalogConfirm = false, fullCatalog = false }) {
  return request(
    `${API_URL}/kaspi/confirm`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        job_id: jobId,
        require_full_catalog_confirm: requireFullCatalogConfirm,
        full_catalog: fullCatalog,
      }),
    },
    'Не удалось собрать прайс-лист',
  );
}

/* Скачивание файла джобы: blob + имя из Content-Disposition */
export async function downloadPricelist(jobId) {
  const res = await doFetch(`${API_URL}/kaspi/pricelist/${encodeURIComponent(jobId)}/download`, {
    credentials: 'include',
  });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    return { ok: false, status: res.status, error: extractErrorMessage(data, 'Файл недоступен') };
  }
  const blob = await res.blob();
  const cd = res.headers.get('content-disposition') || '';
  const utf8 = /filename\*=UTF-8''([^;]+)/i.exec(cd);
  const ascii = /filename="([^"]+)"/i.exec(cd);
  const name = utf8 ? decodeURIComponent(utf8[1]) : ascii ? ascii[1] : 'kaspi_pricelist';
  return { ok: true, blob, name };
}

export function searchkeysUrl() {
  return `${API_URL}/kaspi/searchkeys.xlsx`;
}

/* Скачивание произвольного авторизованного URL (searchkeys) */
export async function downloadSearchkeys() {
  const res = await doFetch(searchkeysUrl(), { credentials: 'include' });
  if (!res.ok) {
    const data = await res.json().catch(() => null);
    return { ok: false, status: res.status, error: extractErrorMessage(data, 'Файл недоступен') };
  }
  const blob = await res.blob();
  return { ok: true, blob, name: 'kaspi_searchkeys.xlsx' };
}

/* ==================== Kaspi Shop API: BYO-токен (Коммит 12) ====================
 *
 * Контур по умолчанию ВЫКЛЮЧЕН на сервере (KASPI_API_ENABLED=false):
 * все эндпоинты отвечают 404 KASPI_API_DISABLED. UI это штатно понимает:
 * getCredentials() возвращает {disabled: true} — карточка токена скрывается.
 *
 * Токен хранится на сервере зашифрованным (MultiFernet), наружу отдаётся
 * только маска «••••1234». Справочники кэшируются 24 ч.
 */

export const KASPI_API_ERROR_CODES = [
  'KASPI_API_DISABLED',
  'KASPI_TOKEN_INVALID',
  'KASPI_TOKEN_MISSING',
  'KASPI_API_RATE_LIMITED',
  'KASPI_API_BUDGET',
  'KASPI_API_UNAVAILABLE',
  'KASPI_API_CB',
  'KASPI_VAULT_UNCONFIGURED',
];

function apiRequest(url, options = {}, fallback = 'Kaspi API: что-то пошло не так') {
  return request(url, options, fallback);
}

/* Токен: сохранение (сервер проверит его живым вызовом), маска, revoke */
export function saveApiToken(token) {
  return apiRequest(
    `${API_URL}/kaspi-api/credentials`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    },
    'Не удалось сохранить токен',
  );
}

export async function getApiTokenInfo() {
  const res = await apiRequest(`${API_URL}/kaspi-api/credentials`, {}, 'Не удалось получить токен');
  if (!res.ok && res.status === 404) {
    const code = res.data?.error?.code;
    if (code === 'KASPI_API_DISABLED') return { ok: true, disabled: true, data: { has_token: false } };
  }
  return res;
}

export function revokeApiToken() {
  return apiRequest(`${API_URL}/kaspi-api/credentials`, { method: 'DELETE' }, 'Не удалось удалить токен');
}

/* Справочники (для форм и guard'ов) */
export function getApiCategories() {
  return apiRequest(`${API_URL}/kaspi-api/specs/categories`, {}, 'Не удалось получить категории');
}

export function getApiAttributes(category) {
  return apiRequest(
    `${API_URL}/kaspi-api/specs/attributes?category=${encodeURIComponent(category)}`,
    {},
    'Не удалось получить характеристики',
  );
}

export function getApiAttributeValues(category, attribute) {
  return apiRequest(
    `${API_URL}/kaspi-api/specs/attribute-values?category=${encodeURIComponent(category)}&attribute=${encodeURIComponent(attribute)}`,
    {},
    'Не удалось получить значения',
  );
}

/* Импорт-джобы */
export function createApiImportJob(items) {
  return apiRequest(
    `${API_URL}/kaspi-api/import-jobs`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    },
    'Не удалось поставить импорт в очередь',
  );
}

export function getApiImportJob(jobId) {
  return apiRequest(
    `${API_URL}/kaspi-api/import-jobs/${encodeURIComponent(jobId)}`,
    {},
    'Задача не найдена',
  );
}

/* ==================== Write-контур: создание карточек (Коммит 13) ====================
 *
 * Dry-run (preview) не делает write-вызовов; commit отправляет партию через
 * очередь kaspi_api с ledger-идемпотентностью и guard'ами. Rollback честный:
 * API Kaspi не удаляет карточки — показываем инструкции ручной деактивации.
 */

export function writePreview({ productIds, category = null }) {
  return apiRequest(
    `${API_URL}/kaspi-write/preview`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ product_ids: productIds, category }),
    },
    'Dry-run не выполнен',
  );
}

export function writeCommit({ jobId, confirmGuards = [] }) {
  return apiRequest(
    `${API_URL}/kaspi-write/commit`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId, confirm_guards: confirmGuards }),
    },
    'Отправка не выполнена',
  );
}

export function writeJob(jobId) {
  return apiRequest(`${API_URL}/kaspi-write/jobs/${encodeURIComponent(jobId)}`, {}, 'Задача не найдена');
}

export function writeRetry(jobId) {
  return apiRequest(
    `${API_URL}/kaspi-write/retry`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    },
    'Повтор не выполнен',
  );
}

export function writeRollback(jobId) {
  return apiRequest(
    `${API_URL}/kaspi-write/rollback`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    },
    'Откат не выполнен',
  );
}

export function writeOps(skip = 0, limit = 50) {
  return apiRequest(`${API_URL}/kaspi-write/ops?skip=${skip}&limit=${limit}`, {}, 'Аудит недоступен');
}

/* Авто-feed (opt-in): публичная ссылка для кабинета Kaspi */
export function enableFeed({ consent, company = '', merchantid = '' }) {
  return apiRequest(
    `${API_URL}/kaspi-write/feed`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ consent, company, merchantid }),
    },
    'Не удалось включить авто-feed',
  );
}

export function feedStatus() {
  return apiRequest(`${API_URL}/kaspi-write/feed`, {}, 'Состояние feed недоступно');
}

export function disableFeed() {
  return apiRequest(`${API_URL}/kaspi-write/feed`, { method: 'DELETE' }, 'Не удалось выключить feed');
}

/* Дифф-предпросмотр прайс-листа (файловая полоса, Коммит 13) */
export function pricelistDiffPreview(jobId) {
  return apiRequest(
    `${API_URL}/kaspi/pricelist/preview`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ job_id: jobId }),
    },
    'Дифф недоступен',
  );
}
