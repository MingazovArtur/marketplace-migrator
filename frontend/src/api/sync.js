/* Синхронизация (Коммит 15): настройки opt-in + свои запуски тика. */

import { API_URL, doFetch, extractErrorMessage, getAuthHeaders } from './client';

async function request(url, options = {}, fallback = 'Синхронизация: что-то пошло не так') {
  const res = await doFetch(url, { ...getAuthHeaders(), ...options });
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data, error: res.ok ? null : extractErrorMessage(data, fallback) };
}

export function getSyncSettings() {
  return request(`${API_URL}/sync/settings`, {}, 'Настройки синхронизации недоступны');
}

export function putSyncSettings(payload) {
  return request(
    `${API_URL}/sync/settings`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    'Не удалось сохранить настройки',
  );
}

export function getSyncRuns(limit = 20) {
  return request(`${API_URL}/sync/runs?limit=${limit}`, {}, 'История запусков недоступна');
}
