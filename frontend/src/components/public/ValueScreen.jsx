import React, { useMemo } from 'react';
import Button from '../common/Button';
import Icon from '../icons';
import IssuesChips from './IssuesChips';
import BeforeAfterTable from './BeforeAfterTable';

/**
 * S2 — ValueScreen (Коммит 4): ценность переноса на одном экране.
 *
 *  - карточки сводки payload.summary (rows_parsed, fill_pct, ready/blocked,
 *    automapped_pct);
 *  - IssuesChips — read-only чипы проблем с тултипами fix_hint;
 *  - селектор цели (площадки из /config) → POST target (пересчёт);
 *  - BeforeAfterTable — 3 строки с подсветкой изменённых полей;
 *  - блок rules_applied: правила пересчёта цен применяются ПРИ ВЫГРУЗКЕ
 *    (в демо показываем, не применяем — честность цифр);
 *  - бейдж needs_review по маппингу.
 */

const PLATFORM_LABELS = {
  ozon: 'Ozon',
  wildberries: 'Wildberries',
  yandex: 'Яндекс Маркет',
  magnit: 'Магнит Маркет',
  megamarket: 'Мегамаркет',
  holodilnik: 'Холодильник.ру',
  aliexpress: 'AliExpress',
  uzum: 'Uzum Market',
};

const StatCard = ({ label, value, hint, tone }) => (
  <div className={`card pub-stat-card ${tone ? `pub-stat-${tone}` : ''}`}>
    <div className="pub-stat-value">{value}</div>
    <div className="pub-stat-label">{label}</div>
    {hint && <div className="pub-stat-hint">{hint}</div>}
  </div>
);

const ValueScreen = ({ payload, config, busy, error, onChangeTarget, onOpenGate, onReset }) => {
  const s = payload?.summary || {};
  const rows = payload?.preview_rows || [];
  const rules = payload?.rules_applied || [];

  const platforms = useMemo(
    () =>
      config?.platforms?.length
        ? config.platforms
        : Object.entries(PLATFORM_LABELS).map(([id, name]) => ({ id, name })),
    [config],
  );

  const sourceLabel = PLATFORM_LABELS[payload?.source_platform] || payload?.source_platform || '—';
  const needsReviewCount = rows.filter((r) => r.after?.needs_review).length;

  return (
    <section className="pub-value" aria-label="Результат переноса">
      <header className="header">
        <div>
          <h1 className="header-title">
            {s.rows_parsed} из {s.rows_total} карточек: {sourceLabel} →{' '}
            {PLATFORM_LABELS[payload?.target_platform] || payload?.target_platform}
          </h1>
          <p className="header-subtitle">
            Вот что получится после переноса. Полный файл с ценами и характеристиками скачаете
            после регистрации.
          </p>
        </div>
        <div className="header-actions">
          <Button variant="outline" onClick={onReset}>
            Другой файл
          </Button>
        </div>
      </header>

      {/* Карточки сводки */}
      <div className="pub-stat-grid">
        <StatCard
          label="карточек распознано"
          value={s.rows_parsed}
          hint={s.rows_skipped > 0 ? `${s.rows_skipped} строк пропущено` : null}
        />
        <StatCard label="заполненность полей" value={`${s.fill_pct ?? 0}%`} />
        <StatCard
          label="готовы к выгрузке"
          value={s.ready_count ?? 0}
          tone="ok"
          hint={`заблокировано: ${s.blocked_count ?? 0}`}
        />
        <StatCard
          label="категорий смаплено автоматически"
          value={`${s.automapped_pct ?? 0}%`}
          hint={needsReviewCount > 0 ? `${needsReviewCount} требуют проверки` : null}
        />
      </div>

      {/* Проблемы: read-only чипы в языке баннера пропусков */}
      <IssuesChips issues={payload?.issues} />

      {/* Смена цели: пересчёт сводки под другую площадку */}
      <div className="card pub-target-card">
        <label className="form-label" htmlFor="pub-value-target">
          Целевая площадка
        </label>
        <div className="pub-target-row">
          <select
            id="pub-value-target"
            className="form-input"
            value={payload?.target_platform || 'ozon'}
            disabled={busy}
            onChange={(e) => onChangeTarget(e.target.value)}
            style={{ maxWidth: 280 }}
          >
            {platforms.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          {busy && (
            <span className="pub-target-busy">
              <Icon name="refresh" size={16} /> Пересчитываем…
            </span>
          )}
        </div>
        {error && (
          <div className="alert alert-error" style={{ marginTop: '0.5rem' }}>
            <div>{error.message}</div>
          </div>
        )}
      </div>

      {/* До/после: 3 строки, подсветка изменений */}
      <h2 className="pub-section-title">Карточки: было → станет</h2>
      <BeforeAfterTable rows={rows.slice(0, 3)} />

      {/* Правила пересчёта: применяются при выгрузке, не в демо */}
      {rules.length > 0 && (
        <div className="alert alert-info" style={{ marginBottom: '0.75rem' }}>
          <div>
            <strong>Правила пересчёта (применяются при выгрузке):</strong>
            <ul className="pub-rules-list">
              {rules.map((r) => (
                <li key={r.code}>
                  {r.description}
                  {r.editable ? ' — можно изменить в настройках' : ''}
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {/* CTA: гейт регистрации */}
      <div className="pub-gate-cta">
        <Button onClick={onOpenGate} disabled={busy}>
          <Icon name="export" size={16} /> Скачать готовый файл
        </Button>
        <span className="pub-gate-note">
          бесплатно {payload?.gate?.free_sku ?? config?.free_sku ?? 10} SKU — без карты
        </span>
      </div>
    </section>
  );
};

export default ValueScreen;
