import React from 'react';

/**
 * BeforeAfterTable (S2, Коммит 4) — до/после: первые 3 строки payload.preview_rows
 * с подсветкой изменённых полей (категория → целевая, needs_review).
 *
 * payload.preview_rows: [{before: {name, sku, price, category, photos_count},
 *                          after: {...before, category, target_category_id, needs_review}}]
 */

const fmtPrice = (v) =>
  typeof v === 'number' ? v.toLocaleString('ru-RU', { maximumFractionDigits: 2 }) + ' ₽' : '—';

const Cell = ({ children, changed }) => (
  <td className={changed ? 'pub-ba-cell pub-ba-changed' : 'pub-ba-cell'}>{children}</td>
);

const BeforeAfterTable = ({ rows }) => {
  if (!rows?.length) return null;

  return (
    <div className="table-scroll" style={{ marginBottom: '0.75rem' }}>
      <table className="pub-ba-table" aria-label="Карточки до и после переноса">
        <thead>
          <tr>
            <th>Поле</th>
            {rows.map((r, i) => (
              <th key={r.after?.sku || i}>
                {r.before?.name?.slice(0, 60) || 'Товар'}
                {r.after?.needs_review && (
                  <span className="badge badge-pending" style={{ marginLeft: '0.4rem' }}>
                    нужно проверить категорию
                  </span>
                )}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          <tr>
            <td className="pub-ba-field">Артикул</td>
            {rows.map((r, i) => (
              <Cell key={i}>{r.before?.sku || '—'}</Cell>
            ))}
          </tr>
          <tr>
            <td className="pub-ba-field">Цена</td>
            {rows.map((r, i) => (
              <Cell key={i}>{fmtPrice(r.before?.price)}</Cell>
            ))}
          </tr>
          <tr>
            <td className="pub-ba-field">Фото</td>
            {rows.map((r, i) => (
              <Cell key={i}>{r.before?.photos_count ?? 0} шт.</Cell>
            ))}
          </tr>
          <tr>
            <td className="pub-ba-field">Категория (было)</td>
            {rows.map((r, i) => (
              <Cell key={i}>{r.before?.category || '—'}</Cell>
            ))}
          </tr>
          <tr>
            <td className="pub-ba-field">Категория (станет)</td>
            {rows.map((r, i) => (
              <Cell key={i} changed={(r.after?.category || '') !== (r.before?.category || '')}>
                {r.after?.category || '—'}
              </Cell>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
};

export default BeforeAfterTable;
