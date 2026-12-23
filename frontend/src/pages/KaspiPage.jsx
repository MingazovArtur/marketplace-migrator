/* Kaspi.kz — файловая полоса (Коммит 11): снапшот каталога, матчинг,
 * прайс-лист Excel PP1–PP5 / XML kaspiShopping с delist-guard.
 *
 * Честная рамка (гайд docs/kaspi-api.md):
 *  - прайс-лист ОБНОВЛЯЕТ существующие карточки: новые создаются в
 *    кабинете (ZIP-шаблоны, до 3 рабочих дней) — API-создание в Коммитах 12/13;
 *  - товары, отсутствующие в прайс-листе, снимаются с продажи (§5.2) —
 *    перед сборкой файла явный баннер: подтвердить риск или собрать
 *    полный каталог (merge со снапшотом);
 *  - Excel недоступен при >5 складах — файл собирается в XML (§5.1).
 *
 * Анонимный режим (SEO-CTA /app/kaspi): объяснение полосы + вход.
 */

import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { productsApi } from '../api/products';
import * as kaspiApi from '../api/kaspi';
import KaspiApiTokenCard from '../components/kaspi/KaspiApiTokenCard';
import KaspiWritePanel from '../components/kaspi/KaspiWritePanel';

const KASPI_GUIDE_URL = 'https://guide.kaspi.kz/partner/ru/shop/api/goods';

const BADGE = {
  auto: { label: 'авто', bg: '#0a7d33' },
  review: { label: 'проверить', bg: '#b8860b' },
  none: { label: 'нет совпадения', bg: '#b3261e' },
};
const BC = { ok: '#0a7d33', warn: '#b8860b', error: '#b3261e' };

const th = { textAlign: 'left', padding: '0.45rem 0.6rem', borderBottom: '1px solid #e3e6ee', fontSize: '0.88rem' };
const td = { padding: '0.45rem 0.6rem', borderBottom: '1px solid #eef0f5', fontSize: '0.9rem', verticalAlign: 'top' };
const input = { font: 'inherit', padding: '0.45rem 0.65rem', border: '1px solid #cfd4e0', borderRadius: 8, minWidth: 120 };
const btn = (primary) => ({
  font: 'inherit',
  fontWeight: 600,
  padding: '0.55rem 1.1rem',
  borderRadius: 8,
  border: primary ? 'none' : '1px solid #6366f1',
  background: primary ? '#6366f1' : '#fff',
  color: primary ? '#fff' : '#6366f1',
  cursor: 'pointer',
});

function Badge({ kind }) {
  const cfg = BADGE[kind] || BADGE.none;
  return (
    <span style={{ background: cfg.bg, color: '#fff', borderRadius: 999, padding: '0.15rem 0.6rem', fontSize: '0.78rem', whiteSpace: 'nowrap' }}>
      {cfg.label}
    </span>
  );
}

export default function KaspiPage({ isAuthenticated = false, onOpenAuth, onNotify }) {
  /* --- снапшот каталога --- */
  const [catalog, setCatalog] = useState(null);
  const [uploading, setUploading] = useState(false);

  /* --- товары и матчинг --- */
  const [selected, setSelected] = useState(new Set());
  const [matches, setMatches] = useState(null);
  const [matching, setMatching] = useState(false);

  /* --- прайс-лист --- */
  const [warehouses, setWarehouses] = useState([{ store_id: 'PP1', stock: 0 }]);
  const [preorderDays, setPreorderDays] = useState('');
  const [company, setCompany] = useState('');
  const [merchantid, setMerchantid] = useState('');
  const [preview, setPreview] = useState(null);
  const [delistConfirm, setDelistConfirm] = useState(false);
  const [confirmed, setConfirmed] = useState(null);
  const [busy, setBusy] = useState(false);

  const productsQuery = useQuery({
    queryKey: ['kaspi-products'],
    queryFn: () => productsApi.getProducts({ limit: 100, sort: 'created_desc' }),
    enabled: isAuthenticated,
    staleTime: 30_000,
  });
  const products = useMemo(() => productsQuery.data?.products ?? [], [productsQuery.data]);

  const notify = (msg) => onNotify?.(msg);

  /* ---------- действия ---------- */

  async function handleUpload(e) {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    setUploading(true);
    const res = await kaspiApi.uploadCatalog(file);
    setUploading(false);
    if (!res.ok) return notify(res.error);
    setCatalog(res.data);
    setMatches(null);
    setPreview(null);
    notify(`Снапшот каталога загружен: ${res.data.items} карточек`);
    const cat = await kaspiApi.getCatalog();
    if (cat.ok) setCatalog(cat.data);
  }

  async function handleMatch() {
    const ids = [...selected];
    if (!ids.length) return notify('Выберите товары для проверки');
    setMatching(true);
    const res = await kaspiApi.matchProducts(ids);
    setMatching(false);
    if (!res.ok) return notify(res.error);
    setMatches({ byId: new Map(res.data.items.map((i) => [i.product_id, i])), thresholds: res.data.thresholds });
  }

  async function handlePreview() {
    const ids = [...selected];
    if (!ids.length) return notify('Выберите товары для прайс-листа');
    const wh = warehouses.filter((w) => w.store_id.trim());
    if (!wh.length) return notify('Укажите хотя бы один склад (код из кабинета Kaspi)');
    setBusy(true);
    const res = await kaspiApi.queuePricelist({
      productIds: ids,
      warehouses: wh,
      preorderDays: preorderDays ? Number(preorderDays) : null,
      company,
      merchantid,
    });
    setBusy(false);
    if (!res.ok) return notify(res.error);
    setPreview(res.data);
    setDelistConfirm(false);
    setConfirmed(null);
  }

  async function handleConfirm({ fullCatalog = false } = {}) {
    if (!preview) return;
    setBusy(true);
    const res = await kaspiApi.confirmJob({
      jobId: preview.job_id,
      requireFullCatalogConfirm: delistConfirm,
      fullCatalog,
    });
    setBusy(false);
    if (!res.ok) {
      // 409 KASPI_DELIST_GUARD — ожидаемое ветвление, показываем баннер
      if (res.status === 409) {
        setPreview((p) => ({ ...p, delist: res.data?.error?.details ?? p.delist }));
        notify('Частичный прайс-лист: подтвердите снятие товаров или соберите полный каталог');
        return;
      }
      return notify(res.error);
    }
    setConfirmed(res.data);
    notify(`Прайс-лист собран: ${res.data.rows} строк (${res.data.format.toUpperCase()})`);
    download();
  }

  async function download() {
    if (!preview?.job_id) return;
    const res = await kaspiApi.downloadPricelist(preview.job_id);
    if (!res.ok) return notify(res.error);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(res.blob);
    a.download = res.name || `kaspi_pricelist.${confirmed?.format || 'xlsx'}`;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  async function handleSearchkeys() {
    const res = await kaspiApi.downloadSearchkeys();
    if (!res.ok) return notify(res.error);
    const a = document.createElement('a');
    a.href = URL.createObjectURL(res.blob);
    a.download = res.name;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  function toggleProduct(id) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  /* ---------- анонимный режим (SEO-CTA) ---------- */

  if (!isAuthenticated) {
    return (
      <div className="view-content">
        <header className="header">
          <h1 className="header-title">Kaspi.kz: прайс-лист и привязка карточек</h1>
          <p className="header-subtitle">
            Переносим товары с Ozon и Wildberries на Kaspi: сопоставляем ваши карточки с каталогом,
            собираем прайс-лист Excel PP1–PP5 или XML и защищаем от случайного снятия товаров с продажи.
          </p>
        </header>
        <div className="card" style={{ padding: '1.5rem' }}>
          <p style={{ margin: '0 0 1rem' }}>
            <b>Что умеет файловая полоса:</b> снапшот каталога из кабинета Kaspi, автопривязка товаров
            по SKU и названию, прайс-лист с остатками по складам и предзаказом, предупреждение о
            частичной выгрузке (товары вне файла снимаются с продажи). Новые карточки создаются в
            кабинете Kaspi — честно и без «магии».
          </p>
          <p style={{ margin: 0 }}>
            <button type="button" style={btn(true)} onClick={() => onOpenAuth?.()}>
              Войти и собрать прайс-лист
            </button>
          </p>
        </div>
      </div>
    );
  }

  /* ---------- авторизованный режим ---------- */

  const delist = preview?.delist;
  const needCard = preview?.need_card ?? [];

  return (
    <div className="view-content">
      <header className="header">
        <h1 className="header-title">Kaspi.kz — прайс-лист и привязка карточек</h1>
        <p className="header-subtitle">
          Прайс-лист обновляет существующие карточки продавца. Новые карточки создаются в кабинете
          (ZIP-шаблоны, проверка до 3 рабочих дней) — прямая выгрузка через API в разработке.
        </p>
        <div className="header-actions">
          <a href={KASPI_GUIDE_URL} target="_blank" rel="noopener noreferrer" style={{ fontSize: '0.9rem' }}>
            Гайд Kaspi для партнёров ↗
          </a>
        </div>
      </header>

      {/* Токен Kaspi Shop API (Коммит 12): карточка рендерится только когда
          контур включен на сервере — иначе файловая полоса честно без API */}
      <KaspiApiTokenCard onNotify={notify} />

      {/* Шаг 1: снапшот каталога */}
      <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
        <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>1. Снапшот каталога Kaspi</h2>
        <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
          В кабинете Kaspi: Управление товарами → Прайс-лист → «Скачать в Excel» (с текущим каталогом)
          и загрузите файл здесь. Снапшот нужен для привязки карточек и защиты от снятия товаров с продажи.
        </p>
        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <input type="file" accept=".xlsx" onChange={handleUpload} disabled={uploading} />
          {uploading && <span style={{ color: '#4b5261' }}>Загрузка…</span>}
          {catalog && (
            <span style={{ color: '#0a7d33', fontSize: '0.9rem' }}>
              {catalog.count} карточек
              {catalog.warehouses?.length ? `, склады: ${catalog.warehouses.join(', ')}` : ''}
            </span>
          )}
        </div>
        {!catalog && (
          <p style={{ margin: '0.85rem 0 0', color: '#b8860b', fontSize: '0.88rem' }}>
            Без снапшота прайс-лист соберётся, но delist-защита работать не сможет — мы не будем знать
            полный каталог.
          </p>
        )}
      </div>

      {/* Шаг 2: товары и матчинг */}
      <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
        <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>2. Товары и привязка к карточкам</h2>
        <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
          Выберите товары (до 100) и проверьте совпадения с каталогом: точный SKU — привязка
          автоматически, близкое название — на проверку, остальное — карточку создать в кабинете.
        </p>
        {productsQuery.isLoading ? (
          <p style={{ color: '#4b5261' }}>Загрузка товаров…</p>
        ) : !products.length ? (
          <p style={{ color: '#4b5261' }}>Товаров нет — импортируйте выгрузку Ozon/WB в разделе «Товары».</p>
        ) : (
          <>
            <div style={{ maxHeight: 260, overflow: 'auto', border: '1px solid #eef0f5', borderRadius: 10, marginBottom: '0.85rem' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                <thead>
                  <tr>
                    <th style={{ ...th, width: 34 }} />
                    <th style={th}>Товар</th>
                    <th style={th}>SKU</th>
                    <th style={th}>Цена</th>
                  </tr>
                </thead>
                <tbody>
                  {products.map((p) => (
                    <tr key={p.id} style={{ background: selected.has(p.id) ? '#f6f5ff' : undefined }}>
                      <td style={td}>
                        <input type="checkbox" checked={selected.has(p.id)} onChange={() => toggleProduct(p.id)} />
                      </td>
                      <td style={td}>{p.name}</td>
                      <td style={td}>{p.sku || <span style={{ color: '#b3261e' }}>нет</span>}</td>
                      <td style={td}>{p.price}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <button type="button" style={btn(false)} onClick={handleMatch} disabled={matching || !selected.size}>
              {matching ? 'Проверяем…' : `Проверить совпадения (${selected.size})`}
            </button>
          </>
        )}

        {matches && (
          <div style={{ marginTop: '1rem', border: '1px solid #eef0f5', borderRadius: 10, overflow: 'auto' }}>
            <table style={{ width: '100%', borderCollapse: 'collapse' }}>
              <thead>
                <tr>
                  <th style={th}>Товар</th>
                  <th style={th}>Штрихкод (НКТ)</th>
                  <th style={th}>Карточка Kaspi</th>
                  <th style={th}>Совпадение</th>
                </tr>
              </thead>
              <tbody>
                {[...matches.byId.values()].map((m) => (
                  <tr key={m.product_id}>
                    <td style={td}>{m.name}</td>
                    <td style={td}>
                      {m.barcode.value ? (
                        <span style={{ color: BC[m.barcode.level] }}>
                          {m.barcode.value} — {m.barcode.hint}
                        </span>
                      ) : (
                        <span style={{ color: '#b3261e' }}>не указан</span>
                      )}
                    </td>
                    <td style={td}>{m.match ? `${m.match.sku} · ${m.match.model}` : '—'}</td>
                    <td style={td}>
                      {m.match ? (
                        <>
                          <Badge kind={m.match.decision} />{' '}
                          <span style={{ color: '#4b5261', fontSize: '0.82rem' }}>{Math.round(m.match.score * 100)}%</span>
                        </>
                      ) : (
                        <Badge kind="none" />
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Write-контур (Коммит 13): создание карточек через API — между
          снапшотом и прайс-листом; скрыт при выключенном контуре */}
      <KaspiWritePanel products={products} selected={selected} onNotify={notify} />

      {/* Шаг 3: прайс-лист */}
      <div className="card" style={{ padding: '1.25rem 1.5rem', marginBottom: '1.25rem' }}>
        <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>3. Прайс-лист</h2>
        <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
          Склады — коды из кабинета (Склады и магазины). До 5 складов — Excel PP1–PP5, больше —
          XML-файл (Kaspi не принимает Excel при 6+ складах). Остаток берётся из товара, иначе —
          значение склада по умолчанию.
        </p>

        <div style={{ display: 'grid', gap: '0.5rem', marginBottom: '0.85rem' }}>
          {warehouses.map((w, i) => (
            <div key={i} style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
              <input
                style={input}
                value={w.store_id}
                placeholder="Код склада (PP1)"
                onChange={(e) => setWarehouses((ws) => ws.map((x, j) => (j === i ? { ...x, store_id: e.target.value } : x)))}
              />
              <input
                style={{ ...input, width: 90 }}
                type="number"
                min="0"
                value={w.stock}
                placeholder="Остаток"
                onChange={(e) => setWarehouses((ws) => ws.map((x, j) => (j === i ? { ...x, stock: Number(e.target.value) || 0 } : x)))}
              />
              {warehouses.length > 1 && (
                <button type="button" style={{ ...btn(false), padding: '0.35rem 0.7rem' }} onClick={() => setWarehouses((ws) => ws.filter((_, j) => j !== i))}>
                  Убрать
                </button>
              )}
            </div>
          ))}
          {warehouses.length < 20 && (
            <div>
              <button type="button" style={{ ...btn(false), padding: '0.35rem 0.8rem' }} onClick={() => setWarehouses((ws) => [...ws, { store_id: '', stock: 0 }])}>
                + склад
              </button>
            </div>
          )}
        </div>

        <div style={{ display: 'flex', gap: '0.75rem', flexWrap: 'wrap', marginBottom: '1rem' }}>
          <label style={{ fontSize: '0.9rem', display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
            Предзаказ (дни, ≤30)
            <input style={{ ...input, width: 80 }} type="number" min="0" max="30" value={preorderDays} onChange={(e) => setPreorderDays(e.target.value)} placeholder="—" />
          </label>
          <label style={{ fontSize: '0.9rem', display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
            Компания (XML)
            <input style={input} value={company} onChange={(e) => setCompany(e.target.value)} placeholder="для XML-файла" />
          </label>
          <label style={{ fontSize: '0.9rem', display: 'flex', gap: '0.4rem', alignItems: 'center' }}>
            MerchantID (XML)
            <input style={input} value={merchantid} onChange={(e) => setMerchantid(e.target.value)} placeholder="ID продавца" />
          </label>
        </div>

        <button type="button" style={btn(true)} onClick={handlePreview} disabled={busy || !selected.size}>
          Предпросмотр прайс-листа
        </button>

        {preview && (
          <div style={{ marginTop: '1rem' }}>
            <p style={{ margin: '0 0 0.5rem' }}>
              Формат: <b>{preview.format.toUpperCase()}</b>
              {!preview.excel_available && ' (Excel недоступен: складов больше 5)'} · строк:{' '}
              <b>{preview.rows_count}</b> · лимит: {preview.quota.used}/{preview.quota.limit} SKU в месяц
            </p>
            {preview.unmatched_count > 0 && (
              <p style={{ margin: '0 0 0.5rem', color: '#b8860b', fontSize: '0.9rem' }}>
                {preview.unmatched_count} товаров нет в вашем каталоге Kaspi — в кабинете они попадут в
                «Нераспознанные → Без привязки», привяжите вручную.
              </p>
            )}
            {needCard.length > 0 && (
              <details style={{ marginBottom: '0.75rem' }}>
                <summary style={{ cursor: 'pointer', color: '#b3261e', fontWeight: 600 }}>
                  {needCard.length} товаров не войдут в файл (нужна карточка в кабинете)
                </summary>
                <ul style={{ fontSize: '0.88rem', color: '#4b5261' }}>
                  {needCard.map((n) => (
                    <li key={n.product_id}>
                      {n.name} — {n.reason}
                    </li>
                  ))}
                </ul>
              </details>
            )}

            {delist && delist.would_delist > 0 && !confirmed && (
              <div
                style={{
                  border: '1px solid #f0c36d',
                  background: '#fdf6e3',
                  borderRadius: 10,
                  padding: '0.9rem 1.1rem',
                  margin: '0.5rem 0 0.85rem',
                }}
              >
                <p style={{ margin: '0 0 0.5rem', fontWeight: 600 }}>
                  Частичный прайс-лист: {delist.would_delist} из {delist.snapshot_total} карточек
                  каталога не попадут в файл и будут сняты с продажи
                </p>
                {delist.sample_skus?.length > 0 && (
                  <p style={{ margin: '0 0 0.6rem', fontSize: '0.86rem', color: '#4b5261' }}>
                    Например: {delist.sample_skus.join(', ')}
                  </p>
                )}
                <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center', fontSize: '0.92rem', marginBottom: '0.6rem' }}>
                  <input type="checkbox" checked={delistConfirm} onChange={(e) => setDelistConfirm(e.target.checked)} />
                  Понимаю: эти товары снимутся с продажи, подтверждаю
                </label>
                <div style={{ display: 'flex', gap: '0.6rem', flexWrap: 'wrap' }}>
                  <button type="button" style={btn(true)} onClick={() => handleConfirm({ fullCatalog: true })} disabled={busy}>
                    Собрать полный каталог (рекомендуем)
                  </button>
                  <button type="button" style={btn(false)} onClick={() => handleConfirm()} disabled={busy || !delistConfirm}>
                    {busy ? 'Собираем…' : 'Всё равно собрать частичный'}
                  </button>
                </div>
              </div>
            )}

            {(delist?.would_delist === 0 || confirmed) && !confirmed && (
              <p style={{ margin: '0.5rem 0 0' }}>
                <button type="button" style={btn(true)} onClick={() => handleConfirm()} disabled={busy}>
                  {busy ? 'Собираем…' : 'Сформировать файл'}
                </button>
              </p>
            )}

            {confirmed && (
              <div style={{ border: '1px solid #bfe3c6', background: '#f0faf2', borderRadius: 10, padding: '0.9rem 1.1rem' }}>
                <p style={{ margin: '0 0 0.5rem' }}>
                  <b>Готово:</b> {confirmed.rows} строк, формат {confirmed.format.toUpperCase()}
                  {confirmed.delist_after > 0 && (
                    <span style={{ color: '#b3261e' }}> · внимание: {confirmed.delist_after} карточек снимется с продажи</span>
                  )}
                </p>
                <p style={{ margin: 0, fontSize: '0.9rem', color: '#4b5261' }}>
                  Загрузите файл в кабинете: Управление товарами → Прайс-лист → «Загрузить прайс-лист»
                  (обновление ~15 минут).{' '}
                  <button
                    type="button"
                    onClick={() => download()}
                    style={{
                      border: 'none',
                      background: 'none',
                      padding: 0,
                      font: 'inherit',
                      color: 'var(--accent-primary, #6366f1)',
                      textDecoration: 'underline',
                      cursor: 'pointer',
                    }}
                  >
                    Скачать повторно
                  </button>
                </p>
              </div>
            )}
          </div>
        )}
      </div>

      {/* Search keys + честные примечания */}
      <div className="card" style={{ padding: '1.25rem 1.5rem' }}>
        <h2 style={{ margin: '0 0 0.5rem', fontSize: '1.15rem' }}>Поисковые запросы</h2>
        <p style={{ margin: '0 0 0.85rem', color: '#4b5261', fontSize: '0.92rem' }}>
          Скачайте XLSX «SKU + поисковый запрос» по вашим товарам — вспомогательный артефакт для
          ручной загрузки в кабинете (формат кабинета сверьте с его шаблоном).
        </p>
        <button type="button" style={btn(false)} onClick={handleSearchkeys}>
          Скачать kaspi_searchkeys.xlsx
        </button>
        <p style={{ margin: '1rem 0 0', fontSize: '0.86rem', color: '#4b5261' }}>
          Новые карточки: кабинет → Управление товарами → Добавить товар (или ZIP-шаблоны), проверка
          до 3 рабочих дней. Дубли привязываются к существующим карточкам автоматически. Цены — целые
          тенге, предзаказ — до 30 дней.
        </p>
      </div>
    </div>
  );
}
