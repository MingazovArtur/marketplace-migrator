/* Токен Kaspi Shop API (Коммит 12): BYO-карточка на странице Kaspi.
 *
 * Контур выключен на сервере (KASPI_API_ENABLED=false — дефолт) → карточка
 * не рендерится вовсе: getApiTokenInfo() возвращает {disabled: true}.
 * Токен хранится зашифрованным, наружу — только маска «••••1234»:
 * после сохранения поле очищается, показать токен повторно нельзя.
 */

import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import * as kaspiApi from '../../api/kaspi';

const inputStyle = {
  font: 'inherit',
  padding: '0.45rem 0.65rem',
  border: '1px solid #cfd4e0',
  borderRadius: 8,
  minWidth: 240,
};
const btn = (primary) => ({
  font: 'inherit',
  fontWeight: 600,
  padding: '0.5rem 1rem',
  borderRadius: 8,
  border: primary ? 'none' : '1px solid #6366f1',
  background: primary ? '#6366f1' : '#fff',
  color: primary ? '#fff' : '#6366f1',
  cursor: 'pointer',
});

export default function KaspiApiTokenCard({ onNotify }) {
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const queryClient = useQueryClient();

  const infoQuery = useQuery({
    queryKey: ['kaspi-api-token'],
    queryFn: kaspiApi.getApiTokenInfo,
    staleTime: 30_000,
  });

  // Контур выключен конфигурацией сервера — карточки нет, файловая полоса
  // не обещает того, чего пока нет (честная рамка Коммитов 11–13)
  if (infoQuery.isLoading || infoQuery.data?.disabled) return null;

  const info = infoQuery.data?.data ?? {};

  async function handleSave() {
    const value = token.trim();
    if (!value) return onNotify?.('Вставьте токен из кабинета Kaspi');
    setBusy(true);
    const res = await kaspiApi.saveApiToken(value);
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    setToken('');
    await queryClient.invalidateQueries({ queryKey: ['kaspi-api-token'] });
    onNotify?.(`Токен сохранён (${res.data.masked_last4}) — карточки можно создавать через API`);
  }

  async function handleRevoke() {
    setBusy(true);
    const res = await kaspiApi.revokeApiToken();
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    await queryClient.invalidateQueries({ queryKey: ['kaspi-api-token'] });
    onNotify?.('Токен удалён — контур API выключен для вашего аккаунта');
  }

  return (
    <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
      <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>Токен Kaspi Shop API</h2>
      <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
        Токен из кабинета (Настройки → Токен API, доступен руководителю компании) позволяет
        создавать карточки товаров напрямую через API — без ZIP-шаблонов. Токен хранится
        зашифрованным и никогда не показывается повторно.
      </p>
      {info.has_token ? (
        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: '0.95rem' }}>
            Токен: <b>{info.masked_last4}</b>
            {info.last_checked_at && (
              <span style={{ color: '#4b5261', fontSize: '0.86rem' }}>
                {' '}
                · проверен{' '}
                {new Date(info.last_checked_at).toLocaleString('ru-RU', { dateStyle: 'short', timeStyle: 'short' })}
                {info.last_check_ok === false && ' — не прошёл проверку, обновите его'}
              </span>
            )}
          </span>
          <button type="button" style={btn(false)} onClick={handleRevoke} disabled={busy}>
            Удалить токен
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <input
            style={inputStyle}
            type="password"
            value={token}
            placeholder="Вставьте токен из кабинета Kaspi"
            onChange={(e) => setToken(e.target.value)}
            autoComplete="off"
          />
          <button type="button" style={btn(true)} onClick={handleSave} disabled={busy || !token.trim()}>
            {busy ? 'Проверяем…' : 'Сохранить токен'}
          </button>
        </div>
      )}
    </div>
  );
}
