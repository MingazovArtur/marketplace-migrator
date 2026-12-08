import React, { useCallback, useEffect, useMemo, useState } from 'react';
import Icon from '../icons';
import { api } from '../../api';

/**
 * PreexportChecklist (Коммит 17) — чеклист документов подтверждения
 * соответствия перед выгрузкой + warning-и проверок (EAN/GTIN checksum,
 * ТН ВЭД). Чипы — в визуальном языке IssuesChips (gap-chip).
 *
 * Данные: GET /api/preexport/checks?ids=&platform= (30/min/user);
 * статусы: PATCH /api/products/{id}/certs (radio have/missing/unknown +
 * номер/срок). Проверки справочные, НЕ блокируют выгрузку и не являются
 * юридической консультацией — дисклеймер в футере блока.
 */

const CODE_LABELS = {
  BARCODE_MISSING: 'нет штрихкода',
  BARCODE_CHECKSUM: 'штрихкод не сходится',
  BARCODE_DUPLICATE: 'дубль штрихкода',
  TNVED_MISSING_REGULATED: 'нужен ТН ВЭД',
  CERT_MISSING: 'нет документа',
  CERT_EXPIRED: 'документ истёк',
  CERT_UNKNOWN: 'код не в справочнике',
};

const STATUS_OPTIONS = [
  { value: 'have', label: 'Есть' },
  { value: 'missing', label: 'Нет' },
  { value: 'unknown', label: 'Не знаю' },
  { value: 'not_required', label: 'Не требуется' },
];

const chipClass = (severity) =>
  severity === 'error' ? 'gap-chip pub-issue-chip pub-issue-chip-error' : 'gap-chip pub-issue-chip pub-issue-chip-warning';

const PreexportChecklist = ({ platform, productIds, compact = false }) => {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [drafts, setDrafts] = useState({});

  const idsKey = useMemo(() => (productIds || []).slice(0, 200).join(','), [productIds]);

  const reload = useCallback(async () => {
    if (!platform || !idsKey) return;
    setLoading(true);
    setError('');
    try {
      const ids = idsKey.split(',').map(Number).filter(Boolean);
      const res = await api.runChecks(platform, ids);
      setData(res);
      setDrafts({});
    } catch (e) {
      setError(e.message || 'Проверки недоступны');
    } finally {
      setLoading(false);
    }
  }, [platform, idsKey]);

  useEffect(() => {
    reload();
  }, [reload]);

  const issues = useMemo(() => {
    const all = [];
    (data?.issues || []).forEach((block) =>
      (block.issues || []).forEach((i) => all.push({ ...i, product_id: block.product_id }))
    );
    // агрегат по кодам — как IssuesChips
    const buckets = new Map();
    for (const i of all) {
      const entry = buckets.get(i.code) || { code: i.code, level: i.level, count: 0, hint: i.fix_hint };
      entry.count += 1;
      if (i.level === 'error') entry.level = 'error';
      buckets.set(i.code, entry);
    }
    return [...buckets.values()];
  }, [data]);

  const checklist = useMemo(
    () => (data?.checklist || []).filter((c) => c.required && c.required.length > 0),
    [data]
  );

  const draftFor = (pid, docType, field) =>
    drafts?.[`${pid}:${docType}`]?.[field];

  const setDraft = (pid, docType, field, value) => {
    const key = `${pid}:${docType}`;
    setDrafts((d) => ({ ...d, [key]: { ...(d[key] || {}), [field]: value } }));
  };

  const saveDoc = async (pid, docType, current) => {
    const draft = drafts?.[`${pid}:${docType}`] || {};
    const status = draft.status ?? current.status ?? 'unknown';
    const number = draft.number ?? current.number ?? '';
    const expires = draft.expires_at ?? current.expires_at?.slice(0, 10) ?? '';
    setSaving(true);
    try {
      await api.setCerts(pid, [
        {
          doc_type: docType,
          status,
          number: number || null,
          expires_at: expires || null,
        },
      ]);
      await reload();
    } catch (e) {
      setError(e.message || 'Не удалось сохранить');
    } finally {
      setSaving(false);
    }
  };

  if (!platform || !productIds?.length) return null;

  return (
    <div className="card" style={{ padding: '0.9rem 1rem', marginBottom: '0.75rem' }}>
      <h4 style={{ margin: '0 0 0.5rem', display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
        <Icon name="check" size={16} /> Проверки перед выгрузкой (штрихкоды и документы)
      </h4>

      {loading && (
        <div className="progress-status" style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
          <div className="spinner spinner-dark" /> Проверяем штрихкоды и документы...
        </div>
      )}
      {error && (
        <div className="alert alert-warning" style={{ margin: 0 }}>
          <div>{error}</div>
        </div>
      )}

      {!loading && !error && issues.length === 0 && checklist.length === 0 && (
        <div className="alert alert-success" style={{ margin: 0 }}>
          <div>
            Замечаний нет: штрихкоды в порядке, документы по чеклисту не требуются либо отмечены.
          </div>
        </div>
      )}

      {!loading && issues.length > 0 && (
        <div
          className={`alert gaps-banner ${issues.some((i) => i.level === 'error') ? 'alert-error' : 'alert-warning'}`}
          style={{ marginBottom: '0.6rem' }}
          role="status"
        >
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.35rem', alignItems: 'center' }}>
            <strong>⚠️ Проверьте перед выгрузкой —</strong>
            {issues.map((i) => (
              <span
                key={i.code}
                className={chipClass(i.level)}
                title={i.hint || ''}
              >
                {CODE_LABELS[i.code] || i.code.toLowerCase()} <strong>{i.count}</strong>
              </span>
            ))}
          </div>
        </div>
      )}

      {!loading && checklist.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.5rem' }}>
          {!compact && (
            <p style={{ color: 'var(--text-secondary)', fontSize: '0.82rem', margin: 0 }}>
              По коду ТН ВЭД площадка может запросить документы подтверждения соответствия.
              Отметьте, что уже есть — предупреждения уйдут из сводки.
            </p>
          )}
          {checklist.slice(0, compact ? 3 : 20).map((entry) => (
            <div
              key={entry.product_id}
              style={{
                padding: '0.5rem 0.6rem',
                background: 'var(--bg-secondary)',
                borderRadius: '6px',
                borderLeft: '3px solid var(--primary, #6366f1)',
              }}
            >
              <div style={{ fontWeight: 600, marginBottom: '0.35rem' }}>
                #{entry.product_id} · ТН ВЭД {entry.tnved}
              </div>
              {(entry.required || []).map((doc) => (
                <div
                  key={doc.doc_type}
                  style={{ display: 'flex', flexWrap: 'wrap', gap: '0.4rem', alignItems: 'center', padding: '0.3rem 0' }}
                >
                  <span style={{ fontWeight: 600, fontSize: '0.85rem' }}>{doc.doc_label}</span>
                  <span style={{ color: 'var(--text-muted)', fontSize: '0.78rem' }}>{doc.regulation}</span>
                  <span style={{ display: 'inline-flex', gap: '0.25rem' }}>
                    {STATUS_OPTIONS.map((opt) => (
                      <label
                        key={opt.value}
                        style={{
                          fontSize: '0.78rem',
                          cursor: 'pointer',
                          padding: '0.1rem 0.4rem',
                          borderRadius: 999,
                          border: '1px solid var(--border, #ccc)',
                          background:
                            (drafts?.[`${entry.product_id}:${doc.doc_type}`]?.status ?? doc.status) === opt.value
                              ? 'var(--primary, #6366f1)'
                              : 'transparent',
                          color:
                            (drafts?.[`${entry.product_id}:${doc.doc_type}`]?.status ?? doc.status) === opt.value
                              ? '#fff'
                              : 'inherit',
                        }}
                      >
                        <input
                          type="radio"
                          name={`cert-${entry.product_id}-${doc.doc_type}`}
                          checked={(drafts?.[`${entry.product_id}:${doc.doc_type}`]?.status ?? doc.status) === opt.value}
                          onChange={() => setDraft(entry.product_id, doc.doc_type, 'status', opt.value)}
                          style={{ display: 'none' }}
                        />
                        {opt.label}
                      </label>
                    ))}
                  </span>
                  <input
                    type="text"
                    placeholder="номер"
                    defaultValue={doc.number || draftFor(entry.product_id, doc.doc_type, 'number') || ''}
                    onChange={(e) => setDraft(entry.product_id, doc.doc_type, 'number', e.target.value)}
                    style={{ width: 130, fontSize: '0.78rem', padding: '0.2rem 0.4rem' }}
                  />
                  <input
                    type="date"
                    defaultValue={
                      (drafts?.[`${entry.product_id}:${doc.doc_type}`]?.expires_at ||
                        doc.expires_at ||
                        ''
                    ).slice(0, 10)
                    }
                    onChange={(e) => setDraft(entry.product_id, doc.doc_type, 'expires_at', e.target.value)}
                    style={{ width: 140, fontSize: '0.78rem', padding: '0.2rem 0.4rem' }}
                  />
                  <button
                    type="button"
                    className="btn btn-outline"
                    style={{ fontSize: '0.78rem', padding: '0.2rem 0.6rem' }}
                    disabled={saving}
                    onClick={() => saveDoc(entry.product_id, doc.doc_type, doc)}
                  >
                    Сохранить
                  </button>
                </div>
              ))}
            </div>
          ))}
          {checklist.length > (compact ? 3 : 20) && (
            <p style={{ fontSize: '0.8rem', color: 'var(--text-secondary)', margin: 0 }}>
              …и ещё {checklist.length - (compact ? 3 : 20)} товаров с чеклистом
            </p>
          )}
        </div>
      )}

      <p style={{ color: 'var(--text-muted)', fontSize: '0.75rem', margin: '0.6rem 0 0' }}>
        Чеклист справочный и не является юридической консультацией: форма подтверждения зависит
        от назначения и возраста потребителя. Финальное решение — орган по сертификации.
        {data?.snapshot_date ? ` Справочник от ${data.snapshot_date}.` : ''}
      </p>
    </div>
  );
};

export default PreexportChecklist;
