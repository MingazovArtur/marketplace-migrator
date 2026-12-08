/* Проверки перед выгрузкой (Коммит 17): EAN/GTIN checksum + чеклист
 * сертификатов по ТН ВЭД. Проверки справочные и бесплатные — не paywall. */

import { API_URL, enc, getHeaders, doFetch, safeError } from './client';

export const preexportApi = {
  /* GET /api/preexport/checks?ids=&platform= — issues + чеклист */
  runChecks: async (platform, ids) => {
    const q = new URLSearchParams({ platform, ids: ids.join(',') });
    const res = await doFetch(`${API_URL}/preexport/checks?${q.toString()}`, {
      headers: getHeaders(),
    });
    if (!res.ok) throw new Error(await safeError(res, 'Не удалось выполнить проверки'));
    return res.json();
  },

  /* PATCH /api/products/{id}/certs — upsert статусов документов */
  setCerts: async (productId, docs) => {
    const res = await doFetch(`${API_URL}/products/${enc(productId)}/certs`, {
      method: 'PATCH',
      headers: getHeaders(),
      body: JSON.stringify({ docs }),
    });
    if (!res.ok) throw new Error(await safeError(res, 'Не удалось сохранить статус документа'));
    return res.json();
  },

  /* GET /api/preexport/cert-rules?tnved= — справочная запись по коду */
  certRules: async (tnved) => {
    const q = new URLSearchParams({ tnved });
    const res = await doFetch(`${API_URL}/preexport/cert-rules?${q.toString()}`, {
      headers: getHeaders(),
    });
    if (!res.ok) throw new Error(await safeError(res, 'Справочник недоступен'));
    return res.json();
  },
};
