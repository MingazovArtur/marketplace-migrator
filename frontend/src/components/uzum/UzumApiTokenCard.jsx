/* Карточка ключа Uzum Seller Open API (Коммит 14, прод-бета).
 *
 * Контур выключен на сервере (UZUM_API_ENABLED=false — дефолт) → карточка
 * не рендерится: getApiKeyInfo() возвращает {disabled: true}. Ключ хранится
 * зашифрованным, наружу — только маска «••••1234».
 *
 * Диагностика (ТЗ 14.2): пользователь проверяет СВОЙ ключ сам — shops +
 * stocks(1) + products(1), маскированный отчёт {shops, stocks_ok,
 * products_ok, latency_ms, request_ids} и подсказки по 401/403.
 */

import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import * as uzumApi from '../../api/uzum';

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
const BETA_BADGE = {
  display: 'inline-block',
  marginLeft: '0.5rem',
  padding: '0.1rem 0.5rem',
  borderRadius: 999,
  background: '#fef3c7',
  color: '#92400e',
  border: '1px solid #fcd34d',
  fontSize: '0.75rem',
  fontWeight: 700,
  verticalAlign: 'middle',
};

export default function UzumApiTokenCard({ onNotify }) {
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState(null);
  const queryClient = useQueryClient();

  const infoQuery = useQuery({
    queryKey: ['uzum-api-key'],
    queryFn: uzumApi.getApiKeyInfo,
    staleTime: 30_000,
  });

  // Контур выключен конфигурацией сервера — карточки нет (честная рамка)
  if (infoQuery.isLoading || infoQuery.data?.disabled) return null;

  const info = infoQuery.data?.data ?? {};

  async function handleSave() {
    const value = token.trim();
    if (!value) return onNotify?.('Вставьте ключ из кабинета Uzum (раздел «Ключи API»)');
    setBusy(true);
    const res = await uzumApi.saveApiKey(value);
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    setToken('');
    await queryClient.invalidateQueries({ queryKey: ['uzum-api-key'] });
    onNotify?.(
      `Ключ сохранён (${res.data.masked_last4}) — магазин: ${res.data.shops?.[0]?.name ?? '—'}`,
    );
  }

  async function handleRevoke() {
    setBusy(true);
    const res = await uzumApi.revokeApiKey();
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    setReport(null);
    await queryClient.invalidateQueries({ queryKey: ['uzum-api-key'] });
    onNotify?.('Ключ удалён — контур Uzum API выключен для вашего аккаунта');
  }

  async function handleDiagnostics() {
    setBusy(true);
    const res = await uzumApi.runDiagnostics();
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    setReport(res.data);
    onNotify?.(
      res.data.ok ? '✅ Диагностика: ключ работает' : 'Диагностика завершилась с подсказками — см. отчёт',
    );
  }

  const statusText = {
    active: 'действует',
    paused: 'на паузе',
    edit_denied: 'без права записи (403 SKU_UPDATE)',
    revoked: 'отозван',
  }[info.status];

  return (
    <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
      <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>
        Ключ Uzum Seller API
        <span
          style={BETA_BADGE}
          title="Интеграция проверена контракт-тестами по официальной спеке; живые ключи пользователей; обратная связь приветствуется"
        >
          Бета
        </span>
      </h2>
      <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
        Ключ из кабинета Uzum (раздел «Ключи API») позволяет менять цены и остатки
        напрямую через API. Интеграция в бете: проверена контракт-тестами по
        официальной спеке, живую проверку вы делаете сами кнопкой «Проверить ключ».
        Ключ хранится зашифрованным и никогда не показывается повторно.
      </p>

      {info.has_token ? (
        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ fontSize: '0.95rem' }}>
            Ключ: <b>{info.masked_last4}</b>
            {statusText && (
              <span
                style={{
                  color: info.status === 'active' ? '#166534' : '#b3261e',
                  fontSize: '0.86rem',
                }}
              >
                {' '}
                · {statusText}
              </span>
            )}
            {info.status === 'edit_denied' && (
              <span style={{ color: '#b3261e', fontSize: '0.86rem' }}>
                {' '}
                — выпустите ключ с разрешением в кабинете «Ключи API» и сохраните заново
              </span>
            )}
          </span>
          <button type="button" style={btn(false)} onClick={handleDiagnostics} disabled={busy}>
            Проверить ключ
          </button>
          <button type="button" style={btn(false)} onClick={handleRevoke} disabled={busy}>
            Удалить ключ
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <input
            style={inputStyle}
            type="password"
            value={token}
            placeholder="Вставьте ключ из кабинета Uzum («Ключи API»)"
            onChange={(e) => setToken(e.target.value)}
            autoComplete="off"
          />
          <button
            type="button"
            style={btn(true)}
            onClick={handleSave}
            disabled={busy || !token.trim()}
          >
            {busy ? 'Проверяем…' : 'Сохранить ключ'}
          </button>
        </div>
      )}

      {report && (
        <div
          style={{
            marginTop: '0.85rem',
            padding: '0.75rem 1rem',
            borderRadius: 8,
            background: report.ok ? '#f0fdf4' : '#fef2f2',
            border: `1px solid ${report.ok ? '#bbf7d0' : '#fecaca'}`,
            fontSize: '0.9rem',
          }}
        >
          <b>Отчёт диагностики{report.ok ? ' — ключ работает' : ''}</b>
          <ul style={{ margin: '0.4rem 0 0', paddingLeft: '1.2rem' }}>
            <li>
              Магазины: {report.shops?.map((s) => `${s.name} (#${s.id})`).join(', ') || '—'}
            </li>
            <li>Остатки читаются: {report.stocks_ok ? 'да' : 'нет'}</li>
            <li>Карточки читаются: {report.products_ok ? 'да' : 'нет'}</li>
            <li>
              Задержка: магазины {report.latency_ms?.shops ?? '—'} мс · остатки{' '}
              {report.latency_ms?.stocks ?? '—'} мс · карточки {report.latency_ms?.products ?? '—'}{' '}
              мс
            </li>
            {report.request_ids?.length > 0 && (
              <li style={{ color: '#4b5261', fontSize: '0.82rem' }}>
                X-Request-Id: {report.request_ids.join(', ')} — приложите их, если напишете в
                поддержку
              </li>
            )}
            {report.hints?.map((hint, i) => (
              <li key={i} style={{ color: '#b3261e' }}>
                {hint}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
