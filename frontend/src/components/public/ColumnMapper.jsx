import React, { useMemo, useState } from 'react';
import Button from '../common/Button';

/**
 * S2m — ColumnMapper (Коммит 4): unknown-шаблон.
 *
 * Файл не распознан как выгрузка известной площадки — это НЕ ошибка (ТЗ
 * п.6): показываем headers файла, предложенный маппинг (suggest_column_map),
 * чек-лист обязательных полей цели (required_target_fields) и собираем
 * {column_map: семантическое поле → название колонки} → POST /columns → S2.
 */

const FIELD_LABELS = {
  name: 'Наименование',
  sku: 'Артикул (SKU)',
  price: 'Цена',
  description: 'Описание',
  category: 'Категория',
  brand: 'Бренд',
  photos: 'Фото (ссылки)',
};

const ColumnMapper = ({ payload, busy, error, onSubmit, onReset }) => {
  const unknown = payload?.unknown_template || {};
  const headers = unknown.headers || [];
  const suggested = unknown.suggested || {};
  const required = unknown.required_target_fields || [];

  const [map, setMap] = useState(() => {
    const init = {};
    for (const [field, header] of Object.entries(suggested)) init[field] = header || '';
    return init;
  });

  const fields = useMemo(
    () => Array.from(new Set([...Object.keys(suggested), ...Object.keys(FIELD_LABELS)])),
    [suggested],
  );

  const requiredUnmapped = required.filter((f) => !map[f]);

  const change = (field, header) => setMap((m) => ({ ...m, [field]: header }));

  const submit = (e) => {
    e.preventDefault();
    const clean = Object.fromEntries(Object.entries(map).filter(([, h]) => h));
    onSubmit(clean);
  };

  return (
    <section className="card pub-demo-card" aria-label="Сопоставление колонок">
      <header className="pub-demo-head">
        <h2 className="header-title">Файл распознан — сверьте колонки</h2>
        <p className="header-subtitle">
          Мы не нашли этот шаблон среди выгрузок площадок. Подскажите, где что лежит — соберём
          карточки и покажем результат. Обязательные поля отмечены ниже.
        </p>
      </header>

      <form onSubmit={submit}>
        <div className="pub-mapper-grid">
          {fields.map((field) => (
            <div key={field} className="pub-mapper-row">
              <label className="form-label" htmlFor={`pub-map-${field}`}>
                {FIELD_LABELS[field] || field}
                {required.includes(field) && <span className="pub-req-mark"> *</span>}
              </label>
              <select
                id={`pub-map-${field}`}
                className="form-input"
                value={map[field] || ''}
                onChange={(e) => change(field, e.target.value)}
              >
                <option value="">— не выбрано —</option>
                {headers.map((h) => (
                  <option key={h} value={h}>
                    {h}
                  </option>
                ))}
              </select>
            </div>
          ))}
        </div>

        {required.length > 0 && (
          <div className={`alert ${requiredUnmapped.length ? 'alert-warning' : 'alert-success'}`}>
            <div>
              <strong>Обязательные поля цели:</strong>{' '}
              {required.map((f) => (
                <span
                  key={f}
                  className={`gap-chip ${map[f] ? '' : 'pub-issue-chip-warning'}`}
                  title={FIELD_LABELS[f] || f}
                >
                  {FIELD_LABELS[f] || f} {map[f] ? '✓' : '!'}
                </span>
              ))}
            </div>
          </div>
        )}

        {error && (
          <div className="alert alert-error" style={{ marginBottom: '0.75rem' }}>
            <div>{error.message}</div>
          </div>
        )}

        <div className="modal-actions">
          <Button type="submit" disabled={busy || requiredUnmapped.length > 0} loading={busy}>
            Собрать карточки
          </Button>
          <Button type="button" variant="outline" onClick={onReset}>
            Загрузить другой файл
          </Button>
        </div>
      </form>
    </section>
  );
};

export default ColumnMapper;
