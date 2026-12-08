/* Kaspi write-контур (Коммит 13): dry-run таблица old→new, guard-бейджи,
 * чекбоксы подтверждаемых guard'ов, DRY-RUN → LIVE, прогресс модерации,
 * Retry / Restore (rollback-инструкции) и «Аудит» (ledger).
 *
 * Честная рамка: карточка рендерится только при включённом на сервере
 * контуре (writePreview 404 KASPI_API_DISABLED → блок скрыт); rollback
 * НЕ «магический» — API Kaspi не удаляет карточки, показываем инструкции.
 */

import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import * as kaspiApi from '../../api/kaspi';

const GUARD_LABEL = {
  BAD_PRICE: 'цена ≤ 0 / нецелые тенге',
  NEGATIVE_STOCK: 'отрицательный остаток',
  NO_CATEGORY: 'нет категории Kaspi',
  DUPLICATE_BARCODE: 'дубль штрихкода',
  DUPLICATE_CARD: 'карточка уже есть в каталоге',
  BAD_CATEGORY: 'категории нет в справочнике',
  MANDATORY_MISSING: 'обязательная характеристика не заполнена',
  ENUM_INVALID: 'значение вне справочника',
  BAD_SKU: 'SKU: цифры+латиница, ≤20',
  BAD_PHOTOS: 'фото: нужен https-URL',
  PRICE_DEVIATION: 'цена отличается больше 30%',
};
const LEVEL_BG = { blocking: '#b3261e', non_confirmable: '#b8860b', confirmable: '#4a63c4' };
const LEVEL_RU = { blocking: 'исправьте', non_confirmable: 'нельзя отправить', confirmable: 'подтвердите' };

const th = { textAlign: 'left', padding: '0.45rem 0.6rem', borderBottom: '1px solid #e3e6ee', fontSize: '0.88rem' };
const td = { padding: '0.45rem 0.6rem', borderBottom: '1px solid #eef0f5', fontSize: '0.9rem', verticalAlign: 'top' };
const btn = (primary, danger) => ({
  font: 'inherit',
  fontWeight: 600,
  padding: '0.5rem 1rem',
  borderRadius: 8,
  border: danger ? '1px solid #b3261e' : primary ? 'none' : '1px solid #6366f1',
  background: danger ? '#fff' : primary ? '#6366f1' : '#fff',
  color: danger ? '#b3261e' : primary ? '#fff' : '#6366f1',
  cursor: 'pointer',
});

function GuardBadge({ guard }) {
  return (
    <span
      title={guard.message}
      style={{ background: LEVEL_BG[guard.level], color: '#fff', borderRadius: 6, padding: '0.1rem 0.45rem', fontSize: '0.75rem', whiteSpace: 'nowrap', display: 'inline-block', margin: 1 }}
    >
      {GUARD_LABEL[guard.code] || guard.code}
    </span>
  );
}

/* Коммит 17: чипы справочных проверок dry-run (EAN checksum + чеклист
 * ТН ВЭД) — в языке IssuesChips; warning-и, НЕ guard'ы: решение за продавцом */
const PREEXPORT_LABELS = {
  BARCODE_MISSING: 'нет штрихкода',
  BARCODE_CHECKSUM: 'штрихкод не сходится',
  BARCODE_DUPLICATE: 'дубль штрихкода',
  TNVED_MISSING_REGULATED: 'нужен ТН ВЭД',
  CERT_MISSING: 'нет документа',
  CERT_EXPIRED: 'документ истёк',
  CERT_UNKNOWN: 'код не в справочнике',
};

function PreexportChips({ preexport }) {
  const issues = preexport?.issues_by_product || {};
  const counts = new Map();
  Object.values(issues)
    .flat()
    .forEach((i) => {
      const e = counts.get(i.code) || { code: i.code, level: i.level, count: 0 };
      e.count += 1;
      if (i.level === 'error') e.level = 'error';
      counts.set(i.code, e);
    });
  const chips = [...counts.values()];
  if (chips.length === 0) return null;
  return (
    <div
      style={{
        marginTop: '0.75rem',
        padding: '0.6rem 0.8rem',
        background: '#fff8e6',
        border: '1px solid #f0c36d',
        borderRadius: 10,
        fontSize: '0.85rem',
      }}
    >
      <b>⚠️ Справочно перед отправкой (не блокирует):</b>{' '}
      {chips.map((c) => (
        <span
          key={c.code}
          title="Проверки справочные: финальное решение — орган по сертификации и Kaspi"
          style={{
            display: 'inline-block',
            margin: '0.15rem 0.25rem 0.15rem 0',
            padding: '0.1rem 0.55rem',
            borderRadius: 999,
            background: c.level === 'error' ? '#fdeceb' : '#fdf3dd',
            border: `1px solid ${c.level === 'error' ? '#b3261e' : '#e0a92e'}`,
            color: c.level === 'error' ? '#b3261e' : '#8a6116',
          }}
        >
          {PREEXPORT_LABELS[c.code] || c.code.toLowerCase()} · {c.count}
        </span>
      ))}
      <div style={{ marginTop: '0.3rem', fontSize: '0.75rem', color: '#8a8f98' }}>
        Чеклист справочный и не является юридической консультацией: финальное решение — орган по
        сертификации.
      </div>
    </div>
  );
}

export default function KaspiWritePanel({ products, selected, onNotify }) {
  const [preview, setPreview] = useState(null);
  const [category, setCategory] = useState('');
  const [confirmed, setConfirmed] = useState(new Set());
  const [result, setResult] = useState(null);
  const [job, setJob] = useState(null);
  const [rollback, setRollback] = useState(null);
  const [audit, setAudit] = useState(null);
  const [busy, setBusy] = useState(false);

  const categoriesQuery = useQuery({
    queryKey: ['kaspi-api-categories'],
    queryFn: kaspiApi.getApiCategories,
    staleTime: 5 * 60_000,
  });

  // Контур выключен на сервере — панели нет (файловая полоса честно без API)
  const disabled = categoriesQuery.data?.disabled;
  const noToken = categoriesQuery.data?.status === 409;
  if (categoriesQuery.isLoading || disabled) return null;

  const notify = (msg) => onNotify?.(msg);
  const selectedProducts = useMemo(
    () => products.filter((p) => selected.has(p.id)),
    [products, selected],
  );
  const confirmableGuards = useMemo(
    () => preview?.summary?.confirmable ?? [],
    [preview],
  );

  async function handleDryRun() {
    if (!selected.size) return notify('Выберите товары для создания карточек');
    setBusy(true);
    setRollback(null);
    setResult(null);
    const res = await kaspiApi.writePreview({
      productIds: [...selected],
      category: category || null,
    });
    setBusy(false);
    if (!res.ok) return notify(res.error);
    setPreview(res.data);
    setConfirmed(new Set());
  }

  async function handleCommit() {
    setBusy(true);
    const res = await kaspiApi.writeCommit({
      jobId: preview.job_id,
      confirmGuards: [...confirmed],
    });
    setBusy(false);
    if (res.status === 409 && res.data?.error?.code === 'KASPI_WRITE_GUARD') {
      return notify('Подтвердите предупреждения чекбоксами или исправьте товары');
    }
    if (!res.ok) return notify(res.error);
    setResult(res.data);
    setJob({ job_id: preview.job_id, status: 'committed' });
    notify(`Отправлено в Kaspi: ${res.data.summary.pending} карточек (модерация до 3 рабочих дней)`);
  }

  async function refreshJob() {
    if (!job?.job_id) return;
    const res = await kaspiApi.writeJob(job.job_id);
    if (!res.ok) return notify(res.error);
    setJob(res.data);
    setPreview({ ...preview, ...res.data });
  }

  async function handleRetry() {
    setBusy(true);
    const res = await kaspiApi.writeRetry(job.job_id);
    setBusy(false);
    if (!res.ok) return notify(res.error);
    notify(res.data.retried ? `Повтор: ${res.data.retried} карточек` : res.data.message || 'Нет операций для повтора');
    refreshJob();
  }

  async function handleRollback() {
    setBusy(true);
    const res = await kaspiApi.writeRollback(job.job_id);
    setBusy(false);
    if (!res.ok) return notify(res.error);
    setRollback(res.data);
    refreshJob();
  }

  async function handleAudit() {
    const res = await kaspiApi.writeOps(0, 50);
    if (!res.ok) return notify(res.error);
    setAudit(res.data);
  }

  function toggleConfirm(code) {
    setConfirmed((prev) => {
      const next = new Set(prev);
      if (next.has(code)) next.delete(code);
      else next.add(code);
      return next;
    });
  }

  return (
    <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
      <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>Создание карточек через API</h2>
      <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
        Товары уходят в Kaspi напрямую (проверка модерацией — до 3 рабочих дней). Сначала
        DRY-RUN: покажем guard'ы и разницу цен с вашим каталогом, отправка — только после
        вашего подтверждения. Цены и остатки — только прайс-листом (API их не умеет).
      </p>

      {noToken ? (
        <p style={{ margin: 0, color: '#b8860b', fontSize: '0.9rem' }}>
          Сохраните токен Kaspi API в карточке выше — тогда здесь появится создание карточек
          напрямую, без ZIP-шаблонов.
        </p>
      ) : (
        <>
          <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap', marginBottom: '0.85rem' }}>
            <label style={{ fontSize: '0.9rem', display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
              Категория (для товаров без карточки конструктора)
              <select
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                style={{ font: 'inherit', padding: '0.4rem 0.5rem', border: '1px solid #cfd4e0', borderRadius: 8, minWidth: 260 }}
              >
                <option value="">— не выбрана —</option>
                {(categoriesQuery.data?.data?.items ?? []).map((c) => (
                  <option key={c.code} value={c.code}>{c.title}</option>
                ))}
              </select>
            </label>
            <button type="button" style={btn(false)} onClick={handleDryRun} disabled={busy || !selected.size}>
              {busy ? 'Проверяем…' : `DRY-RUN (${selected.size})`}
            </button>
          </div>

          {preview && (
            <div style={{ marginTop: '0.75rem' }}>
              <p style={{ margin: '0 0 0.5rem' }}>
                Пойдут в отправку: <b>{preview.summary.would_create ?? 0}</b>
                {preview.summary.blocked > 0 && (
                  <span style={{ color: '#b3261e' }}> · заблокировано guard'ами: {preview.summary.blocked}</span>
                )}
              </p>
              <PreexportChips preexport={preview.preexport} />
              <div style={{ maxHeight: 300, overflow: 'auto', border: '1px solid #eef0f5', borderRadius: 10, marginBottom: '0.75rem' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr>
                      <th style={th}>Товар</th>
                      <th style={th}>SKU</th>
                      <th style={th}>Цена каталога → новая</th>
                      <th style={th}>Guard'ы</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.rows.map((r) => (
                      <tr key={r.product_id} style={{ background: r.would === 'create' ? '#f0faf2' : '#fdf6e3' }}>
                        <td style={td}>{r.name}</td>
                        <td style={td}>{r.sku || '—'}</td>
                        <td style={td}>
                          {r.old_price != null ? `${r.old_price} → ` : ''}
                          <b>{r.new_price ?? '—'}</b>
                        </td>
                        <td style={td}>
                          {r.guards?.length
                            ? r.guards.map((g) => <GuardBadge key={g.code} guard={g} />)
                            : <span style={{ color: '#0a7d33' }}>ок</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              {confirmableGuards.length > 0 && (
                <div style={{ border: '1px solid #c9d3f0', background: '#f4f6ff', borderRadius: 10, padding: '0.75rem 1rem', marginBottom: '0.75rem' }}>
                  <p style={{ margin: '0 0 0.5rem', fontWeight: 600, fontSize: '0.92rem' }}>
                    Подтверждаемые предупреждения:
                  </p>
                  {confirmableGuards.map((code) => (
                    <label key={code} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', fontSize: '0.9rem', marginBottom: '0.4rem' }}>
                      <input type="checkbox" checked={confirmed.has(code)} onChange={() => toggleConfirm(code)} />
                      <span>
                        {GUARD_LABEL[code] || code} — <span style={{ color: '#4b5261' }}>{LEVEL_RU.confirmable}</span>
                      </span>
                    </label>
                  ))}
                </div>
              )}

              <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap', alignItems: 'center' }}>
                <button type="button" style={btn(true)} onClick={handleCommit} disabled={busy}>
                  {busy ? 'Отправляем…' : 'LIVE: отправить в Kaspi'}
                </button>
                {job?.job_id && (
                  <button type="button" style={btn(false)} onClick={refreshJob}>Обновить статус модерации</button>
                )}
                {job?.job_id && (
                  <button type="button" style={btn(false)} onClick={handleRetry} disabled={busy}>Retry (только failed)</button>
                )}
                {job?.job_id && (
                  <button type="button" style={btn(false, true)} onClick={handleRollback} disabled={busy}>Restore (откат)</button>
                )}
                <button type="button" style={btn(false)} onClick={handleAudit}>Аудит</button>
              </div>

              {result && (
                <div style={{ marginTop: '0.75rem', border: '1px solid #bfe3c6', background: '#f0faf2', borderRadius: 10, padding: '0.75rem 1rem', fontSize: '0.92rem' }}>
                  Отправлено: {result.summary.pending} · пропущено (дубль): {result.summary.skipped} ·
                  заблокировано: {result.summary.blocked} · квота: {result.quota?.used}/{result.quota?.limit} SKU/мес
                </div>
              )}

              {job && job.summary && (
                <div style={{ marginTop: '0.6rem', fontSize: '0.9rem', color: '#4b5261' }}>
                  Статус джобы: <b>{job.status}</b> · ok: {job.summary.ok ?? 0} · failed: {job.summary.failed ?? 0} ·
                  pending (модерация): {job.summary.pending ?? 0} · skipped: {job.summary.skipped ?? 0}
                </div>
              )}

              {rollback && (
                <div style={{ marginTop: '0.75rem', border: '1px solid #f0c36d', background: '#fdf6e3', borderRadius: 10, padding: '0.75rem 1rem', fontSize: '0.9rem' }}>
                  <p style={{ margin: '0 0 0.4rem', fontWeight: 600 }}>{rollback.honest_note}</p>
                  <p style={{ margin: '0 0 0.4rem', color: '#b3261e' }}>{rollback.barcode_note}</p>
                  <ul style={{ margin: 0, paddingLeft: '1.1rem', color: '#4b5261' }}>
                    {rollback.instructions?.map((i) => <li key={i.sku}>{i.instruction}</li>)}
                  </ul>
                </div>
              )}

              {audit && (
                <div style={{ marginTop: '0.75rem', maxHeight: 240, overflow: 'auto', border: '1px solid #eef0f5', borderRadius: 10 }}>
                  <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                    <thead>
                      <tr>
                        <th style={th}>Дата</th>
                        <th style={th}>SKU</th>
                        <th style={th}>Статус</th>
                        <th style={th}>Попытки</th>
                        <th style={th}>Ошибка</th>
                      </tr>
                    </thead>
                    <tbody>
                      {audit.items.map((o) => (
                        <tr key={o.id}>
                          <td style={td}>{o.created_at ? new Date(o.created_at).toLocaleString('ru-RU') : '—'}</td>
                          <td style={td}>{o.sku}</td>
                          <td style={td}>{o.status}</td>
                          <td style={td}>{o.attempts}</td>
                          <td style={{ ...td, color: '#b3261e' }}>{o.error || ''}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
