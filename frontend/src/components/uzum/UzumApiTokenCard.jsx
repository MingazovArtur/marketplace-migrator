/* Карточка подключения Uzum (Коммит 14 → ТЗ 14.2 «Uzum как обычная площадка»).
 *
 * Бывшая карточка ключа со страницы «Uzum API» пересобрана как встраиваемый
 * блок: рендерится внутри общего компонента PlatformConnections (профиль)
 * и inline в модалке выгрузки. Отдельной страницы больше нет.
 *
 * Copy-правила ТЗ 14.2: без технических строк в основном тексте —
 * «Проверить подключение» вместо «Проверить ключ»/«диагностика», ошибки
 * человеческим языком; идентификаторы запросов/время/код ответа — только
 * в свёрнутом блоке «Детали для поддержки» (SupportDetailsBlock). */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';

import * as uzumApi from '../../api/uzum';
import useUzumKeyStatus from '../../hooks/useUzumKeyStatus';
import { humanUzumError } from './uzumHumanErrors';
import SupportDetailsBlock from './SupportDetailsBlock';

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

const STATUS_TEXT = {
  active: 'подключено',
  paused: 'подключено (на паузе)',
  edit_denied: 'ключ без права редактирования',
  revoked: 'отозвано',
};

/* Последняя ошибка: plain-текст наружу + технические значения для блока деталей */
const errorDetailsState = (res) => ({
  code: res.data?.error?.code ?? null,
  httpStatus: res.status ?? null,
  requestId: res.data?.error?.request_id ?? res.data?.error?.request_ids?.[0] ?? null,
  at: new Date().toISOString(),
});

export default function UzumApiTokenCard({ onNotify, compact = false }) {
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState(null);
  const [lastError, setLastError] = useState(null);
  const queryClient = useQueryClient();
  const keyStatus = useUzumKeyStatus();

  // Контур выключен конфигурацией сервера — карточки нет (честная рамка)
  if (keyStatus.disabled || keyStatus.isLoading) return null;

  const { hasKey, status, masked } = keyStatus;

  async function handleConnect() {
    const value = token.trim();
    if (!value) return onNotify?.('Вставьте ключ из кабинета Uzum (Настройки → Ключи API)');
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.saveApiKey(value);
    setBusy(false);
    if (!res.ok) {
      setLastError(errorDetailsState(res));
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setToken('');
    await queryClient.invalidateQueries({ queryKey: ['uzum-api-key'] });
    onNotify?.(
      `Ключ подключён (${res.data.masked_last4}) — магазин: ${res.data.shops?.[0]?.name ?? '—'}`,
    );
  }

  async function handleDisconnect() {
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.revokeApiKey();
    setBusy(false);
    if (!res.ok) {
      setLastError(errorDetailsState(res));
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setReport(null);
    await queryClient.invalidateQueries({ queryKey: ['uzum-api-key'] });
    onNotify?.('Ключ отключён — цены и остатки можно менять файлом, как обычно');
  }

  async function handleCheck() {
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.runDiagnostics();
    setBusy(false);
    if (!res.ok) {
      setLastError(errorDetailsState(res));
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setReport(res.data);
    onNotify?.(res.data.ok ? 'Проверка подключения: ключ работает' : 'Проверка не прошла — подсказки ниже');
  }

  return (
    <div
      className={`card platform-connection-card ${compact ? 'compact' : ''}`}
      style={{ padding: compact ? '0.9rem 1rem' : '1.25rem 1.5rem' }}
    >
      <h3 style={{ margin: '0 0 0.4rem', fontSize: '1rem' }}>Uzum</h3>

      {!hasKey ? (
        <>
          <p style={{ margin: '0 0 0.6rem', color: '#4b5261', fontSize: '0.88rem' }}>
            Ключ создаётся в кабинете Uzum: Настройки → Ключи API. Выберите доступ на
            редактирование цен и остатков.
          </p>
          <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center', flexWrap: 'wrap' }}>
            <input
              style={inputStyle}
              type="password"
              value={token}
              placeholder="Ключ из кабинета Uzum"
              onChange={(e) => setToken(e.target.value)}
              autoComplete="off"
            />
            <button
              type="button"
              style={btn(true)}
              onClick={handleConnect}
              disabled={busy || !token.trim()}
            >
              {busy ? 'Подключаем…' : 'Подключить'}
            </button>
          </div>
        </>
      ) : (
        <>
          <div style={{ display: 'flex', gap: '0.6rem', alignItems: 'center', flexWrap: 'wrap' }}>
            <span style={{ fontSize: '0.92rem' }}>
              Ключ: <b>{masked}</b>
              {STATUS_TEXT[status] && (
                <span style={{ color: status === 'active' ? '#166534' : '#b3261e', fontSize: '0.86rem' }}>
                  {' '}
                  · {STATUS_TEXT[status]}
                </span>
              )}
            </span>
            <button type="button" style={btn(false)} onClick={handleCheck} disabled={busy}>
              Проверить подключение
            </button>
            <button type="button" style={btn(false)} onClick={handleDisconnect} disabled={busy}>
              Отключить
            </button>
          </div>
          {status === 'edit_denied' && (
            <p style={{ margin: '0.5rem 0 0', color: '#b3261e', fontSize: '0.86rem' }}>
              У ключа нет права менять цены и остатки — выпустите в кабинете Uzum ключ с
              редактированием и подключите его заново.
            </p>
          )}
        </>
      )}

      {report && (
        <div
          style={{
            marginTop: '0.75rem',
            padding: '0.7rem 0.9rem',
            borderRadius: 8,
            background: report.ok ? '#f0fdf4' : '#fef2f2',
            border: `1px solid ${report.ok ? '#bbf7d0' : '#fecaca'}`,
            fontSize: '0.88rem',
          }}
        >
          <b>Проверка подключения{report.ok ? ' — ключ работает' : ''}</b>
          <ul style={{ margin: '0.35rem 0 0', paddingLeft: '1.2rem' }}>
            <li>Магазины: {report.shops?.map((s) => `${s.name} (#${s.id})`).join(', ') || '—'}</li>
            <li>Остатки читаются: {report.stocks_ok ? 'да' : 'нет'}</li>
            <li>Карточки читаются: {report.products_ok ? 'да' : 'нет'}</li>
            {report.hints?.map((hint, i) => (
              <li key={i} style={{ color: '#b3261e' }}>
                {hint}
              </li>
            ))}
          </ul>
          <SupportDetailsBlock
            items={[
              { label: 'Время', value: new Date().toISOString() },
              {
                label: 'Задержка',
                value: `магазины ${report.latency_ms?.shops ?? '—'} мс · остатки ${report.latency_ms?.stocks ?? '—'} мс · карточки ${report.latency_ms?.products ?? '—'} мс`,
              },
            ]}
            requestIds={report.request_ids || []}
          />
        </div>
      )}

      {lastError && (
        <SupportDetailsBlock
          items={[
            { label: 'Время', value: lastError.at },
            { label: 'Код ответа', value: lastError.httpStatus },
          ]}
          requestId={lastError.requestId}
        />
      )}
    </div>
  );
}
