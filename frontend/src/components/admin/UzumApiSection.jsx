/* Админ-секция «Uzum API» (Коммит 14.5): телеметрия вместо пробы.
 *
 * Распределение 401/403/429/5xx, наблюдаемые bucket/burst/replenish/daily,
 * p95 latency, доля edit_denied + кнопка kill-switch (мгновенное
 * выключение контура при инциденте, без рестарта).
 *
 * Стиль AdminPage (useEffect + api-модуль), без react-query: страница
 * исторически рендерится без QueryClientProvider.
 */

import { useEffect, useState } from 'react';

import * as uzumApi from '../../api/uzum';

const btn = (danger) => ({
  font: 'inherit',
  fontWeight: 600,
  padding: '0.45rem 0.9rem',
  borderRadius: 8,
  border: danger ? '1px solid #b3261e' : '1px solid #6366f1',
  background: danger ? '#b3261e' : '#fff',
  color: danger ? '#fff' : '#6366f1',
  cursor: 'pointer',
});
const TH = { textAlign: 'left', padding: '0.35rem 0.6rem', borderBottom: '2px solid #e3e6ef', fontSize: '0.85rem' };
const TD = { padding: '0.35rem 0.6rem', borderBottom: '1px solid #eef0f5', fontSize: '0.9rem' };

export default function UzumApiSection({ onNotify }) {
  const [summary, setSummary] = useState(null);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);

  async function load() {
    const res = await uzumApi.adminUzumSummary();
    if (res.ok) setSummary(res.data);
    setLoaded(true);
  }

  useEffect(() => {
    load();
  }, []);

  async function toggleKillSwitch(enabled) {
    setBusy(true);
    const res = await uzumApi.adminUzumKillSwitch(enabled);
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    if (res.ok && res.data) setSummary(res.data);
    onNotify?.(
      enabled
        ? '✅ Uzum API включён (kill-switch снят)'
        : 'Uzum API выключен (kill-switch): пользователи увидят честную ошибку, .xlsm-полоса работает',
    );
  }

  if (!loaded) return null;

  const flagEnabled = Boolean(summary?.flag_enabled);
  const killActive = Boolean(summary?.kill_switch_active);
  const telemetry = summary?.telemetry ?? {};
  const dist = telemetry.status_distribution ?? {};
  const bucket = telemetry.observed_bucket ?? {};

  return (
    <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1rem' }}>
      <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>Uzum API (Коммит 14, бета)</h2>
      <p style={{ margin: '0 0 0.75rem', color: '#4b5261', fontSize: '0.9rem' }}>
        Телеметрия вместо пробы живым ключом: распределение ответов, наблюдаемые
        лимиты маркета, p95 задержки. Ретеншн 90 дней; без ключей и ПДн.
      </p>

      <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', marginBottom: '0.75rem', alignItems: 'center' }}>
        <span style={{ fontSize: '0.92rem' }}>
          Флаг <b>{flagEnabled ? 'включён' : 'выключен'}</b> (env UZUM_API_ENABLED)
        </span>
        <span style={{ fontSize: '0.92rem' }}>
          Kill-switch:{' '}
          <b style={{ color: killActive ? '#b3261e' : '#166534' }}>
            {killActive ? 'АКТИВЕН (контур погашен)' : 'выключен'}
          </b>
        </span>
        {killActive ? (
          <button type="button" style={btn(false)} onClick={() => toggleKillSwitch(true)} disabled={busy}>
            Включить контур
          </button>
        ) : (
          <button
            type="button"
            style={btn(true)}
            onClick={() => toggleKillSwitch(false)}
            disabled={busy || !flagEnabled}
            title={flagEnabled ? 'Мгновенно погасить контур при инциденте' : 'Сначала включите UZUM_API_ENABLED в .env'}
          >
            Выключить флаг (kill-switch)
          </button>
        )}
      </div>

      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <thead>
          <tr>
            <th style={TH}>Метрика</th>
            <th style={TH}>Значение</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td style={TD}>Всего вызовов ({telemetry.period_days ?? 90} дн.)</td>
            <td style={TD}>{telemetry.total_calls ?? 0}</td>
          </tr>
          <tr>
            <td style={TD}>401 / 403 / 429 / 5xx / прочие</td>
            <td style={TD}>
              {dist['401'] ?? 0} / {dist['403'] ?? 0} / {dist['429'] ?? 0} / {dist['5xx'] ?? 0} /{' '}
              {dist.other ?? 0}
            </td>
          </tr>
          <tr>
            <td style={TD}>Наблюдаемый бакет маркета</td>
            <td style={TD}>
              {bucket.replenish_rate
                ? `replenish ${bucket.replenish_rate}/с · burst ${bucket.burst} · дневной ${bucket.daily_remaining}/${bucket.daily_limit}`
                : 'пока нет ответов с заголовками'}
            </td>
          </tr>
          <tr>
            <td style={TD}>p95 задержки</td>
            <td style={TD}>{telemetry.p95_latency_ms != null ? `${telemetry.p95_latency_ms} мс` : '—'}</td>
          </tr>
          <tr>
            <td style={TD}>Ключи: всего / edit_denied</td>
            <td style={TD}>
              {telemetry.credentials?.total ?? 0} / {telemetry.credentials?.edit_denied ?? 0} (
              {Math.round((telemetry.credentials?.edit_denied_share ?? 0) * 100)}%)
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  );
}
