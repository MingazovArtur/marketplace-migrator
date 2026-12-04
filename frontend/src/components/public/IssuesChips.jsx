import React from 'react';

/**
 * IssuesChips (S2, Коммит 4) — чипы проблем валидации в визуальном языке
 * баннера пропусков (gap-chip): read-only, count, тултип с fix_hint.
 *
 * payload.issues: [{code, severity, field, count, example, fix_hint}] —
 * агрегаты по кодам (services/public_preview.aggregate_issues).
 */

const SEVERITY_CLASS = {
  error: 'pub-issue-chip pub-issue-chip-error',
  warning: 'pub-issue-chip pub-issue-chip-warning',
};

const IssuesChips = ({ issues }) => {
  if (!issues?.length) {
    return (
      <div className="alert alert-success" style={{ marginBottom: '0.75rem' }}>
        <div>Блокирующих проблем не найдено — карточки готовы к переносу.</div>
      </div>
    );
  }

  const errors = issues.filter((i) => i.severity === 'error').length;

  return (
    <div
      className={`alert gaps-banner ${errors ? 'alert-error' : 'alert-warning'}`}
      style={{ marginBottom: '0.75rem' }}
      role="status"
    >
      <div style={{ minWidth: 0 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem', alignItems: 'center' }}>
          <strong>
            {errors ? '❌ Часть карточек не пройдёт модерацию' : '⚠️ Есть замечания'} —{` `}
          </strong>
          {issues.map((i) => (
            <span
              key={i.code}
              className={`gap-chip ${SEVERITY_CLASS[i.severity] || ''}`}
              title={`${i.field}${i.fix_hint ? ` — ${i.fix_hint}` : ''}${i.example ? ` (пример: «${i.example}»)` : ''}`}
            >
              {i.code.replace(/_/g, ' ').toLowerCase()} <strong>{i.count}</strong>
            </span>
          ))}
        </div>
        <div style={{ marginTop: '0.3rem', fontSize: '0.8rem', opacity: 0.75 }}>
          Наведите на чип — покажем, какое поле и как починить. После регистрации недостающие
          поля можно дозаполнить дефолтами.
        </div>
      </div>
    </div>
  );
};

export default IssuesChips;
