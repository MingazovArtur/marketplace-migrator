import React, { useCallback, useEffect, useState } from 'react';
import Button from '../common/Button';
import Icon from '../icons';
import EmptyState from '../common/EmptyState';
import { api } from '../../api';

/**
 * FunnelSection (Коммит 7, I4) — воронка публичного превью в админке.
 *
 * GET /api/admin/funnel?days=14 → {days: [{date, counts}], totals, conversion}:
 *   - карточки конверсий upload→preview→gate→claim
 *     (upload_to_preview = public_parse_ok/public_upload и т.д.);
 *   - таблица «дни × события» (серверные + клиентские beacon);
 *   - кнопка обновления (события пишутся непрерывно) и empty-state
 *     (контур выключен или событий ещё нет).
 */

const FUNNEL_DAYS = 14;

const EVENT_LABELS = {
  public_upload: 'загрузки',
  public_parse_ok: 'разобрано',
  public_parse_fail: 'ошибки разбора',
  public_target_change: 'смена цели',
  public_columns_applied: 'маппинг колонок',
  preview_view: 'просмотры превью',
  gate_click: 'клики по гейту',
  register_from_public: 'регистрации из демо',
  public_claim_ok: 'переносы в аккаунт',
  public_claim_repeat: 'повторные claim',
  public_claim_fail: 'ошибки claim',
  // Коммит 16/16.1: конструктор карточки + спрос на паки
  constructor_session_start: 'сессии конструктора',
  constructor_card_created: 'карточки собраны',
  constructor_export: 'выгрузки конструктора',
  constructor_claim_ok: 'переносы карточек',
  pack_waitlist: 'заявки на паки',
  uzum_waitlist: 'заявки Uzum под ключ',
};

const CONVERSIONS = [
  {
    key: 'upload_to_preview',
    label: 'загрузка → превью',
    hint: 'файл разобрался и показал результат',
  },
  { key: 'preview_to_gate', label: 'превью → гейт', hint: 'дошёл до кнопки скачивания' },
  { key: 'gate_to_claim', label: 'гейт → перенос', hint: 'зарегистрировался и забрал товары' },
  // Коммит 16.1: воронка конструктора «зашёл с SEO → собрал → выгрузил»
  {
    key: 'constructor_session_to_card',
    label: 'конструктор: сессия → карточка',
    hint: 'начал собирать и довёл до создания карточки',
  },
  {
    key: 'constructor_card_to_export',
    label: 'конструктор: карточка → выгрузка',
    hint: 'собрал карточку и скачал шаблон площадки',
  },
];

const pct = (v) => `${Math.round((v || 0) * 100)}%`;

const FunnelSection = () => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await api.getAdminFunnel(FUNNEL_DAYS);
      setData(res);
    } catch (e) {
      setError(e.message || 'Не удалось загрузить воронку');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const hasEvents = data && Object.keys(data.totals || {}).length > 0;
  const eventCols = hasEvents
    ? Object.keys(data.totals).sort((a, b) => data.totals[b] - data.totals[a])
    : [];

  return (
    <div className="card" style={{ padding: '1.25rem', marginBottom: '1rem' }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          gap: '1rem',
          flexWrap: 'wrap',
          marginBottom: '0.75rem',
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: '1.1rem' }}>Воронка публичного демо</h2>
          <p style={{ margin: '0.15rem 0 0', color: 'var(--text-secondary)', fontSize: '0.85rem' }}>
            За {FUNNEL_DAYS} дней: анонимные загрузки → превью → гейт регистрации → перенос
          </p>
        </div>
        <Button variant="outline" onClick={load} disabled={loading} loading={loading}>
          <Icon name="refresh" size={16} /> Обновить
        </Button>
      </div>

      {error && (
        <div className="alert alert-error" style={{ marginBottom: '0.75rem' }}>
          <div>{error}</div>
        </div>
      )}

      {!error && !hasEvents && !loading && (
        <EmptyState
          icon={<Icon name="report" size={40} />}
          title="Событий воронки пока нет"
          description="Появятся после первых загрузок в публичном демо (/app/demo) — если контур включён (PUBLIC_DEMO_ENABLED)."
        />
      )}

      {hasEvents && (
        <>
          <div className="stats-grid" style={{ marginBottom: '1rem' }}>
            {CONVERSIONS.map((c) => (
              <div key={c.key} className="stat-card">
                <div className="stat-value">{pct(data.conversion?.[c.key])}</div>
                <div className="stat-label">{c.label}</div>
                <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>{c.hint}</div>
              </div>
            ))}
            {/* Коммит 16.1: счётчик спроса на платные паки (форма на /pricing) */}
            <div className="stat-card">
              <div className="stat-value">{data.totals?.pack_waitlist || 0}</div>
              <div className="stat-label">заявки на паки</div>
              <div style={{ fontSize: '0.8rem', color: 'var(--text-muted)' }}>
                email с формы /pricing (замер спроса на Коммит 9)
              </div>
            </div>
          </div>

          <div className="table-scroll">
            <table aria-label="События воронки по дням">
              <thead>
                <tr>
                  <th>Дата</th>
                  {eventCols.map((e) => (
                    <th key={e} title={e}>
                      {EVENT_LABELS[e] || e}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.days.map((d) => (
                  <tr key={d.date}>
                    <td>{d.date}</td>
                    {eventCols.map((e) => (
                      <td key={e}>{d.counts[e] ?? 0}</td>
                    ))}
                  </tr>
                ))}
                <tr style={{ fontWeight: 600 }}>
                  <td>Всего</td>
                  {eventCols.map((e) => (
                    <td key={e}>{data.totals[e]}</td>
                  ))}
                </tr>
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
};

export default FunnelSection;
