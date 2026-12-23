/* Uzum write-панель (Коммит 14 → ТЗ 14.2): каталог → предпросмотр → consent →
 * commit → статус → rollback → история операций.
 *
 * Пересобрана как встраиваемый блок: рендерится в модалке выгрузки
 * (embedded, режим «Обновить цены и остатки по API») без отдельной страницы.
 * Без ключа в embedded-режиме не рендерится — карточку подключения рисует
 * вызывающий код (PlatformConnections inline).
 *
 * Copy-правила ТЗ 14.2: «Предпросмотр изменений» вместо технических
 * формулировок, «Применить изменения», «История операций»; ошибки —
 * человеческим языком; технические детали — только в свёрнутом блоке
 * «Детали для поддержки». Механики не меняются: guard-чекбоксы, явный
 * consent, серверная валидация, идемпотентность, откат. */
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';

import * as uzumApi from '../../api/uzum';
import useUzumKeyStatus from '../../hooks/useUzumKeyStatus';
import { humanUzumError } from './uzumHumanErrors';
import SupportDetailsBlock from './SupportDetailsBlock';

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
const numInput = {
  font: 'inherit',
  width: 110,
  padding: '0.3rem 0.45rem',
  border: '1px solid #cfd4e0',
  borderRadius: 6,
};
const GUARD_COLORS = { blocking: '#b3261e', non_confirmable: '#b8860b', confirmable: '#4a63c4' };
const TH = { textAlign: 'left', padding: '0.4rem 0.6rem', borderBottom: '2px solid #e3e6ef', fontSize: '0.85rem' };
const TD = { padding: '0.4rem 0.6rem', borderBottom: '1px solid #eef0f5', fontSize: '0.9rem' };

export default function UzumWritePanel({ onNotify, embedded = false }) {
  const [shopId, setShopId] = useState(null);
  const [edits, setEdits] = useState({}); // `${field}:${sku_id}` -> новое значение
  const [selected, setSelected] = useState({}); // sku-ключ -> true
  const [job, setJob] = useState(null); // предпросмотр/статус задачи
  const [confirmed, setConfirmed] = useState({}); // guard_id -> true
  const [consent, setConsent] = useState(false);
  const [showConsentModal, setShowConsentModal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [ops, setOps] = useState(null);
  const [lastError, setLastError] = useState(null);
  const queryClient = useQueryClient();

  const keyStatus = useUzumKeyStatus();
  const hasKey = keyStatus.hasKey;

  const shopsQuery = useQuery({
    queryKey: ['uzum-shops'],
    queryFn: uzumApi.getShops,
    enabled: hasKey,
    staleTime: 10 * 60_000,
  });
  const shops = shopsQuery.data?.data?.items ?? [];
  const activeShop = shopId ?? shops[0]?.id ?? null;

  const catalogQuery = useQuery({
    queryKey: ['uzum-catalog', activeShop],
    queryFn: () => uzumApi.getCatalog(activeShop),
    enabled: hasKey && !!activeShop,
    staleTime: 5 * 60_000,
  });
  const catalog = catalogQuery.data?.data?.items ?? [];

  useEffect(() => {
    if (!job || !['queued', 'running'].includes(job.status)) return undefined;
    const timer = setInterval(async () => {
      const res = await uzumApi.writeJob(job.job_id);
      if (res.ok) setJob(res.data);
    }, 2500);
    return () => clearInterval(timer);
  }, [job]);

  const opsSelection = useMemo(() => {
    const result = [];
    for (const item of catalog) {
      for (const field of ['price', 'stock']) {
        const key = `${field}:${item.sku_id}`;
        const raw = edits[key];
        if (!selected[key] || raw === undefined || raw === '') continue;
        const value = Number(raw);
        if (Number.isNaN(value)) continue;
        const op = { field, sku_id: item.sku_id };
        if (field === 'price') op.sell_price = Math.round(value);
        else op.amount = Math.round(value);
        result.push(op);
      }
    }
    return result;
  }, [catalog, edits, selected]);

  // Контур выключен конфигурацией сервера — панели нет (честная рамка).
  // Без ключа: embedded молчит (карточку подключения рисует вызывающий код),
  // standalone показывает короткую подсказку.
  if (keyStatus.disabled) return null;
  if (!hasKey) {
    if (embedded) return null;
    return (
      <div className="card" style={{ padding: '1.25rem 1.5rem' }}>
        <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>Цены и остатки через API</h2>
        <p style={{ margin: 0, color: '#4b5261', fontSize: '0.92rem' }}>
          Подключите ключ Uzum в профиле («Подключения площадок») — и можно будет
          менять цены и остатки прямо здесь, с предпросмотром и подтверждением
          изменений. Пока работает файловая полоса: выгрузка .xlsm на странице «Товары».
        </p>
      </div>
    );
  }

  async function handlePreview() {
    if (!opsSelection.length) return onNotify?.('Отметьте товары и введите новые значения');
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.writePreview({ shopId: activeShop, ops: opsSelection });
    setBusy(false);
    if (!res.ok) {
      setLastError({
        at: new Date().toISOString(),
        httpStatus: res.status ?? null,
        requestId: res.data?.error?.request_id ?? null,
      });
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setJob(res.data);
    setConfirmed({});
    setConsent(false);
    onNotify?.('Предпросмотр готов — проверьте изменения перед применением');
  }

  async function doCommit() {
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.writeCommit({
      jobId: job.job_id,
      confirmGuards: Object.keys(confirmed).filter((k) => confirmed[k]),
      consent: true,
    });
    setBusy(false);
    setShowConsentModal(false);
    if (!res.ok) {
      setLastError({
        at: new Date().toISOString(),
        httpStatus: res.status ?? null,
        requestId: res.data?.error?.request_id ?? null,
      });
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setJob((prev) => ({ ...prev, status: 'queued' }));
    await queryClient.invalidateQueries({ queryKey: ['uzum-api-key'] });
    onNotify?.('Отправка поставлена в очередь — следите за статусом ниже');
  }

  function handleCommitClick() {
    // Первый live-commit — модальное подтверждение ответственности
    if (job.consent_required) return setShowConsentModal(true);
    if (!consent) return onNotify?.('Отметьте согласие: цены и остатки изменятся в вашем магазине');
    doCommit();
  }

  async function handleRollback() {
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.writeRollback(job.job_id);
    setBusy(false);
    if (!res.ok) {
      setLastError({
        at: new Date().toISOString(),
        httpStatus: res.status ?? null,
        requestId: res.data?.error?.request_id ?? null,
      });
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setJob(null);
    setConsent(false);
    onNotify?.('Создан предпросмотр отката со старыми значениями — проверьте и примените');
    const rev = await uzumApi.writeJob(res.data.job_id);
    if (rev.ok) setJob(rev.data);
    if (res.data.refused?.length) {
      onNotify?.(`Не всё можно откатить: ${res.data.refused.length} операций без старых значений — инструкции в ответе`);
    }
  }

  async function loadOps() {
    setBusy(true);
    setLastError(null);
    const res = await uzumApi.writeOps(0, 50);
    setBusy(false);
    if (!res.ok) {
      setLastError({
        at: new Date().toISOString(),
        httpStatus: res.status ?? null,
        requestId: res.data?.error?.request_id ?? null,
      });
      return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
    }
    setOps(res.data);
  }

  const confirmable = [];
  for (const row of job?.rows ?? []) {
    for (const g of row.guards ?? []) {
      if (g.level === 'confirmable' && g.confirm_id) confirmable.push(g);
    }
  }

  return (
    <div
      className={embedded ? 'uzum-write-embedded' : 'card'}
      style={embedded ? undefined : { padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}
    >
      <h2 style={{ margin: '0 0 0.5rem', fontSize: embedded ? '1.05rem' : '1.15rem' }}>
        Цены и остатки через API
      </h2>

      {/* Шаг 1: выбор магазина и товаров */}
      {!job && (
        <>
          <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', marginBottom: '0.75rem', flexWrap: 'wrap' }}>
            <label style={{ fontSize: '0.92rem' }}>
              Магазин:{' '}
              <select
                value={activeShop ?? ''}
                onChange={(e) => setShopId(Number(e.target.value))}
                style={{ font: 'inherit', padding: '0.35rem 0.5rem', borderRadius: 6 }}
              >
                {shops.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.name} (#{s.id})
                  </option>
                ))}
              </select>
            </label>
            {catalogQuery.isFetching && <span style={{ color: '#6b7280', fontSize: '0.85rem' }}>каталог обновляется…</span>}
            <button type="button" style={btn(false)} onClick={() => catalogQuery.refetch()} disabled={catalogQuery.isFetching}>
              Обновить каталог
            </button>
          </div>

          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={TH}></th>
                  <th style={TH}>SKU</th>
                  <th style={TH}>Название</th>
                  <th style={TH}>Штрихкод</th>
                  <th style={TH}>Цена, сум</th>
                  <th style={TH}>Новая цена</th>
                  <th style={TH}>Остаток</th>
                  <th style={TH}>Новый остаток</th>
                </tr>
              </thead>
              <tbody>
                {catalog.map((item) => {
                  const priceKey = `price:${item.sku_id}`;
                  const stockKey = `stock:${item.sku_id}`;
                  return (
                    <tr key={item.sku_id}>
                      <td style={TD}>
                        <input type="checkbox" checked={!!selected[priceKey] || !!selected[stockKey]} onChange={() => {
                          const on = selected[priceKey] || selected[stockKey];
                          setSelected((p) => ({ ...p, [priceKey]: !on, [stockKey]: !on }));
                        }} />
                      </td>
                      <td style={TD}>#{item.sku_id}</td>
                      <td style={TD}>{item.sku_title ?? '—'}</td>
                      <td style={TD}>{item.barcode ?? '—'}</td>
                      <td style={TD}>{item.price ?? '—'}</td>
                      <td style={TD}>
                        <input style={numInput} type="number" placeholder={item.price ?? 0}
                          value={edits[priceKey] ?? ''} onChange={(e) => setEdits((p) => ({ ...p, [priceKey]: e.target.value }))} />
                      </td>
                      <td style={TD}>{item.amount ?? '—'}</td>
                      <td style={TD}>
                        <input style={numInput} type="number" placeholder={item.amount ?? 0}
                          value={edits[stockKey] ?? ''} onChange={(e) => setEdits((p) => ({ ...p, [stockKey]: e.target.value }))} />
                      </td>
                    </tr>
                  );
                })}
                {catalog.length === 0 && (
                  <tr>
                    <td style={TD} colSpan={8}>
                      {catalogQuery.isLoading ? 'Каталог загружается…' : 'Нет товаров — обновите каталог или проверьте магазин'}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <div style={{ marginTop: '0.85rem', display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
            <button type="button" style={btn(true)} onClick={handlePreview} disabled={busy || !opsSelection.length}>
              Предпросмотр изменений
            </button>
            <span style={{ color: '#4b5261', fontSize: '0.85rem' }}>
              выбрано операций: {opsSelection.length} — применение только после подтверждения
            </span>
          </div>
        </>
      )}

      {/* Шаг 2: таблица «было → станет» + guard-чекбоксы + consent */}
      {job && (
        <div>
          <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', marginBottom: '0.6rem', flexWrap: 'wrap' }}>
            <b>Предпросмотр {job.kind === 'rollback' && '(откат)'}</b>
            <span style={{ color: '#4b5261', fontSize: '0.86rem' }}>статус: {job.status}</span>
            {['done', 'failed'].includes(job.status) ? (
              <>
                <button type="button" style={btn(false)} onClick={() => setJob(null)}>
                  Новая отправка
                </button>
                <button type="button" style={btn(false, true)} onClick={handleRollback} disabled={busy}>
                  Откатить изменения
                </button>
              </>
            ) : (
              <button type="button" style={btn(false)} onClick={() => setJob(null)} disabled={['queued', 'running'].includes(job.status)}>
                Отмена
              </button>
            )}
          </div>

          <div style={{ overflowX: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={TH}>SKU</th>
                  <th style={TH}>Поле</th>
                  <th style={TH}>Было</th>
                  <th style={TH}>Станет</th>
                  <th style={TH}>Проверки</th>
                </tr>
              </thead>
              <tbody>
                {job.rows?.map((row) => (
                  <tr key={`${row.field}-${row.sku_id}`}>
                    <td style={TD}>#{row.sku_id}</td>
                    <td style={TD}>{row.field === 'price' ? 'цена' : 'остаток'}</td>
                    <td style={TD}>{row.old_value ?? '—'}</td>
                    <td style={TD}>
                      <b>{row.new_value ?? '—'}</b>
                    </td>
                    <td style={TD}>
                      {(row.guards ?? []).map((g) => (
                        <div key={g.code} style={{ display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
                          <span style={{ color: GUARD_COLORS[g.level], fontSize: '0.82rem' }}>● {g.message}</span>
                          {g.level === 'confirmable' && ['preview'].includes(job.status) && (
                            <label style={{ fontSize: '0.82rem', display: 'flex', gap: '0.25rem', alignItems: 'center' }}>
                              <input
                                type="checkbox"
                                checked={!!confirmed[g.confirm_id]}
                                onChange={(e) => setConfirmed((p) => ({ ...p, [g.confirm_id]: e.target.checked }))}
                              />
                              подтверждаю
                            </label>
                          )}
                        </div>
                      ))}
                      {!row.guards?.length && <span style={{ color: '#166534', fontSize: '0.82rem' }}>✓ без замечаний</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {job.status === 'preview' && (
            <div style={{ marginTop: '0.85rem', display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
              <label style={{ fontSize: '0.9rem', display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
                <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
                понимаю, что цены и остатки изменятся в моём магазине Uzum
              </label>
              <button type="button" style={btn(true)} onClick={handleCommitClick} disabled={busy}>
                Применить изменения
              </button>
              {confirmable.length > 0 && !confirmable.every((g) => confirmed[g.confirm_id]) && (
                <span style={{ color: '#b8860b', fontSize: '0.85rem' }}>
                  подтвердите предупреждения по каждой строке
                </span>
              )}
            </div>
          )}

          {(job.status !== 'preview' || job.result) && (
            <div style={{ marginTop: '0.75rem', fontSize: '0.9rem' }}>
              Итог:{' '}
              {job.result
                ? `ок ${job.result.ok} · ошибки ${job.result.failed} · пропущено ${job.result.skipped} · блокировано ${job.result.blocked} · отложено ${job.result.pending}`
                : 'ждём воркера…'}
              {job.error && <div style={{ color: '#b3261e', marginTop: '0.4rem' }}>{job.error}</div>}
              {['done', 'failed'].includes(job.status) && (
                <button type="button" style={{ ...btn(false), marginLeft: '0.75rem' }} onClick={async () => {
                  setBusy(true);
                  const res = await uzumApi.writeRetry(job.job_id);
                  setBusy(false);
                  if (!res.ok) return onNotify?.(humanUzumError(res.data?.error?.code, res.error));
                  onNotify?.(`Повтор: ${res.data.retried} операций снова в очереди`);
                }} disabled={busy}>
                  Повторить неудавшиеся
                </button>
              )}
            </div>
          )}
        </div>
      )}

      {/* Модальное подтверждение первого применения */}
      {showConsentModal && (
        <div style={{ position: 'fixed', inset: 0, background: 'rgba(15,23,42,0.55)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000 }}>
          <div className="card" style={{ maxWidth: 480, padding: '1.5rem', margin: '1rem' }}>
            <h3 style={{ margin: '0 0 0.6rem' }}>Подтвердите первое изменение</h3>
            <p style={{ margin: '0 0 0.75rem', fontSize: '0.94rem', color: '#374151' }}>
              Вы впервые применяете изменения в магазине Uzum через API. Операции
              применяются к живому каталогу: цены и остатки изменятся в вашем магазине.
              Изменения можно откатить (кнопка «Откатить изменения»), но старые значения
              известны только для операций, у которых они были.
            </p>
            <div style={{ display: 'flex', gap: '0.75rem', justifyContent: 'flex-end' }}>
              <button type="button" style={btn(false)} onClick={() => setShowConsentModal(false)}>
                Отмена
              </button>
              <button type="button" style={btn(true)} onClick={doCommit} disabled={busy}>
                Понимаю, применить
              </button>
            </div>
          </div>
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

      {/* История операций (бывший «аудит») */}
      <div style={{ marginTop: '1rem' }}>
        <button type="button" style={btn(false)} onClick={loadOps} disabled={busy}>
          {ops ? 'Обновить историю' : 'История операций'}
        </button>
        {ops && (
          <div style={{ overflowX: 'auto', marginTop: '0.6rem' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={TH}>Отправка</th>
                  <th style={TH}>SKU</th>
                  <th style={TH}>Поле</th>
                  <th style={TH}>Было → стало</th>
                  <th style={TH}>Статус</th>
                  <th style={TH}>Попыток</th>
                  <th style={TH}>Ошибка</th>
                </tr>
              </thead>
              <tbody>
                {ops.items?.map((op) => (
                  <tr key={op.id}>
                    <td style={TD}>{op.job_id.slice(0, 8)}</td>
                    <td style={TD}>#{op.sku_id}</td>
                    <td style={TD}>{op.field === 'price' ? 'цена' : 'остаток'}</td>
                    <td style={TD}>{op.old_value ?? '—'} → {op.new_value ?? '—'}</td>
                    <td style={TD}>{op.status}</td>
                    <td style={TD}>{op.attempts}</td>
                    <td style={TD} title={op.error ?? ''}>{op.error ? op.error.slice(0, 60) : '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
