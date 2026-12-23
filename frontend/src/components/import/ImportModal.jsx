import React, { useState, useEffect, useRef, useCallback } from 'react';
import { Link } from 'react-router-dom';
import Button from '../common/Button';
import Icon from '../icons';
import { PLATFORMS } from '../../utils/platformUtils';
import { api } from '../../api';
import { isDevKeyHints, hintFor, KEY_PLACEHOLDER, YML_PLACEHOLDER } from '../../utils/importHints';

/* Мастер импорта (ТЗ 14.4): единый вход в импорт из контекста каталога —
 * открывается поверх «Товаров» (кнопка «Импорт», empty-state, /products?import=1),
 * отдельного пункта меню больше нет.
 *
 * Вкладки: «Файл Excel/CSV» (рекомендуемый) | «API-ключ» | «YML-фид».
 * Поведение вкладок = существующие флоу без изменений: превью → маппинг
 * колонок → коммит; прогресс и ошибки — тем же языком.
 *
 * Тестовые ключи — только в dev (importHints: подсказки/плейсхолдеры —
 * сворачиваемые константы, в проде их выпадает из бандла).
 *
 * Доступность: фокус-трап при открытии, Esc — с подтверждением при
 * незакоммиченном превью. Мобильная ширина — один столбец, вкладки
 * сегмент-контролом (CSS .import-master-*). */

const YML_CAPABLE_PLATFORMS = new Set(['yandex', 'megamarket', 'holodilnik', 'aliexpress']);

const TABS = [
  { id: 'file', label: 'Файл Excel/CSV' },
  { id: 'api', label: 'API-ключ' },
  { id: 'yml', label: 'YML-фид' },
];

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

const ImportModal = ({ isOpen, onClose, onImport, onFileImport, loading }) => {
  const [selectedPlatform, setSelectedPlatform] = useState('ozon');
  const [importMethod, setImportMethod] = useState('file'); // file | api | yml
  const [authKey, setAuthKey] = useState('');
  const [keyError, setKeyError] = useState('');
  const [selectedFile, setSelectedFile] = useState(null);
  const [isDragging, setIsDragging] = useState(false);
  const [preview, setPreview] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState('');
  const [upsert, setUpsert] = useState(false);
  const [isImported, setIsImported] = useState(false);
  const fileInputRef = useRef(null);
  const modalRef = useRef(null);

  const platform = PLATFORMS.find((p) => p.id === selectedPlatform) || PLATFORMS[0];
  const availableMethods = platform.importMethods || ['key', 'file'];
  const canApi = availableMethods.includes('key');
  const canYml = canApi && YML_CAPABLE_PLATFORMS.has(selectedPlatform);

  const tabEnabled = { file: true, api: canApi, yml: canYml };

  useEffect(() => {
    if (!tabEnabled[importMethod]) setImportMethod('file');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedPlatform]);

  useEffect(() => {
    if (isOpen) {
      setAuthKey('');
      setKeyError('');
      setSelectedFile(null);
      setPreview(null);
      setPreviewError('');
      setIsDragging(false);
      setUpsert(false);
      setIsImported(false);
      setImportMethod('file');
    }
  }, [isOpen]);

  /* ==================== Фокус-трап + Esc с подтверждением ==================== */
  const requestClose = useCallback(() => {
    // Незакоммиченное превью файла — спрашиваем подтверждение (ТЗ 14.4)
    if (preview && !isImported) {
      const ok = window.confirm(
        'У предпросмотра есть несохранённые данные — при закрытии они пропадут. Закрыть импорт?',
      );
      if (!ok) return;
    }
    onClose?.();
  }, [preview, isImported, onClose]);

  useEffect(() => {
    if (!isOpen || !modalRef.current) return undefined;

    const modal = modalRef.current;
    const focusables = () => Array.from(modal.querySelectorAll(FOCUSABLE)).filter(Boolean);

    // Фокус в модалку при открытии
    const first = focusables()[0];
    if (first) first.focus();

    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        requestClose();
        return;
      }
      if (e.key === 'Tab') {
        const list = focusables();
        if (!list.length) return;
        const firstEl = list[0];
        const lastEl = list[list.length - 1];
        if (e.shiftKey && document.activeElement === firstEl) {
          e.preventDefault();
          lastEl.focus();
        } else if (!e.shiftKey && document.activeElement === lastEl) {
          e.preventDefault();
          firstEl.focus();
        } else if (!modal.contains(document.activeElement)) {
          e.preventDefault();
          firstEl.focus();
        }
      }
    };

    modal.addEventListener('keydown', onKeyDown);
    return () => modal.removeEventListener('keydown', onKeyDown);
  }, [isOpen, requestClose]);

  if (!isOpen) return null;

  const changePlatform = (id) => {
    setSelectedPlatform(id);
    setSelectedFile(null);
    setPreview(null);
    setPreviewError('');
    setAuthKey('');
    setKeyError('');
    setIsImported(false);
  };

  const validateKey = (v) => {
    if (!v.trim()) return 'Укажите ключ или ссылку';
    if (importMethod === 'yml' && !/^https?:\/\//i.test(v.trim())) return 'Нужна ссылка на YML-фид (https://…)';
    if (v.trim().length < 3) return 'Слишком короткое значение';
    return null;
  };

  const handleKeyImport = () => {
    const err = validateKey(authKey);
    if (err) {
      setKeyError(err);
      return;
    }
    const k = authKey.trim();
    const full =
      k.startsWith('http://') ||
      k.startsWith('https://') ||
      (k.includes(':') && k.split(':')[0].toLowerCase() === selectedPlatform)
        ? k
        : `${selectedPlatform}:${k}`;
    setIsImported(true);
    onImport(full);
  };

  const downloadTemplate = async () => {
    try {
      await api.downloadImportTemplate(selectedPlatform);
    } catch (e) {
      setPreviewError('Не удалось скачать шаблон: ' + e.message);
    }
  };

  const loadPreview = async (file) => {
    setSelectedFile(file);
    setPreview(null);
    setPreviewError('');
    setPreviewLoading(true);
    setIsImported(false);
    try {
      const data = await api.previewFileImport(selectedPlatform, file);
      if (!data.success) throw new Error(data.detail || 'Не удалось прочитать файл');
      setPreview(data.preview);
    } catch (e) {
      setPreviewError(e.message);
    } finally {
      setPreviewLoading(false);
    }
  };

  const pickFile = (file) => {
    if (!file) return;
    if (!/\.(xlsx|csv)$/i.test(file.name)) {
      setPreviewError('Поддерживаются только файлы .xlsx и .csv');
      return;
    }
    loadPreview(file);
  };

  const onDrop = (e) => {
    e.preventDefault();
    setIsDragging(false);
    pickFile(e.dataTransfer.files?.[0]);
  };

  const confirmFileImport = () => {
    if (!selectedFile || isImported) return;
    setIsImported(true);
    onFileImport(selectedPlatform, selectedFile, upsert ? 'upsert' : 'create');
  };

  const hint = hintFor(selectedPlatform);

  return (
    <div className="modal-overlay" onClick={requestClose}>
      <div
        className="modal import-master"
        ref={modalRef}
        role="dialog"
        aria-modal="true"
        aria-label="Импорт товаров"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <div>
            <h2 className="modal-title">
              <Icon name="import" size={22} /> Импорт товаров
            </h2>
            <p className="modal-subtitle">Загрузка карточек из файлов или по API</p>
          </div>
          <button type="button" className="close-btn" onClick={requestClose} title="Закрыть">
            <Icon name="close" size={16} />
          </button>
        </div>

        {/* Вкладки способа: файл (рекомендуемый) | API-ключ | YML-фид */}
        <div className="import-method-toggle import-master-tabs" role="tablist">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={importMethod === t.id}
              disabled={!tabEnabled[t.id]}
              title={
                tabEnabled[t.id]
                  ? undefined
                  : t.id === 'yml'
                    ? `Для «${platform.name}» импорт по YML недоступен`
                    : `Для «${platform.name}» доступен только импорт из файла`
              }
              className={`toggle-btn ${importMethod === t.id ? 'active' : ''}`}
              onClick={() => setImportMethod(t.id)}
            >
              {t.id === 'file' && <Icon name="file" size={16} />}
              {t.id === 'api' && <Icon name="key" size={16} />}
              {t.id === 'yml' && <Icon name="layers" size={16} />}
              {t.label}
              {t.id === 'file' && <span className="import-master-recommend">рекомендуемый</span>}
            </button>
          ))}
        </div>

        {/* Площадка-источник */}
        <label className="form-label">Площадка-источник:</label>
        <div className="platform-selector">
          {PLATFORMS.map((p) => (
            <button
              key={p.id}
              type="button"
              className={`platform-btn ${selectedPlatform === p.id ? 'platform-btn-active' : ''}`}
              onClick={() => changePlatform(p.id)}
            >
              <div
                className="platform-logo"
                style={{
                  backgroundColor: selectedPlatform === p.id ? p.color : 'var(--bg-tertiary)',
                  color: selectedPlatform === p.id ? 'white' : 'var(--text-muted)',
                }}
              >
                {p.logoText}
              </div>
              <span>{p.name}</span>
            </button>
          ))}
        </div>

        {importMethod === 'file' && (
          <div style={{ display: 'flex', gap: '0.75rem', marginBottom: '0.5rem' }}>
            <Button variant="outline" onClick={downloadTemplate}>
              <Icon name="template" size={16} /> Скачать шаблон
            </Button>
          </div>
        )}

        {/* ==================== Вкладка «Файл» ==================== */}
        {importMethod === 'file' && (
          <>
            <div className="modal-hint-box">
              <span className="hint-icon">
                <Icon name="info" size={18} />
              </span>
              <p>Рекомендуемый способ: выгрузка из кабинета Ozon, WB, Яндекс Маркет или Магнит Маркет</p>
            </div>

            {!preview && !previewLoading && (
              <>
                <div
                  className={`drop-zone ${isDragging ? 'dragging' : ''}`}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setIsDragging(true);
                  }}
                  onDragLeave={(e) => {
                    e.preventDefault();
                    setIsDragging(false);
                  }}
                  onDrop={onDrop}
                  onClick={() => fileInputRef.current?.click()}
                >
                  <div className="drop-zone-icon">
                    <Icon name="file" size={44} />
                  </div>
                  <div className="drop-zone-text">
                    {selectedFile ? (
                      <>
                        <strong>{selectedFile.name}</strong>
                        <br />
                        <small>{(selectedFile.size / 1024).toFixed(1)} KB</small>
                      </>
                    ) : (
                      <>
                        Перетащите файл сюда или <strong>нажмите для выбора</strong>
                        <br />
                        <small>.xlsx / .csv</small>
                      </>
                    )}
                  </div>
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".xlsx,.csv"
                    style={{ display: 'none' }}
                    onChange={(e) => pickFile(e.target.files?.[0])}
                  />
                </div>

                {previewError && (
                  <div className="alert alert-error" style={{ marginTop: '1rem' }}>
                    <div>
                      {previewError}
                      <div style={{ marginTop: '0.75rem', display: 'flex', gap: '0.5rem' }}>
                        <Button variant="outline" onClick={() => setPreviewError('')}>
                          Попробовать другой файл
                        </Button>
                        {selectedFile && (
                          <Button onClick={confirmFileImport} disabled={loading || isImported}>
                            <Icon name="import" size={16} /> Импорт без предпросмотра
                          </Button>
                        )}
                      </div>
                    </div>
                  </div>
                )}
              </>
            )}

            {previewLoading && (
              <div
                className="progress-status"
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '0.5rem',
                }}
              >
                <div className="spinner spinner-dark" />
                Читаем файл и строим предпросмотр...
              </div>
            )}

            {preview && (
              <div className="preview-section">
                <div className="preview-summary">
                  <span>
                    Строк в файле: <b>{preview.total_estimated}</b>
                  </span>
                  <span>
                    Будет импортировано: <b>{preview.valid_estimated}</b>
                  </span>
                  <span>
                    Ошибок: <b>{preview.errors?.length || 0}</b>
                  </span>
                </div>

                {preview.warnings?.length > 0 && (
                  <div className="modal-hint-box">
                    <span className="hint-icon">
                      <Icon name="alert" size={18} />
                    </span>
                    <p>{preview.warnings.map((w) => w.message).join(' ')}</p>
                  </div>
                )}

                <div className="preview-table-wrap">
                  <table className="preview-table">
                    <thead>
                      <tr>
                        {(preview.columns || []).map((c) => (
                          <th key={c}>{c}</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {(preview.preview || []).map((row, i) => (
                        <tr key={i}>
                          {(preview.columns || []).map((c) => (
                            <td key={c} title={String(row[c] ?? '')}>
                              {String(row[c] ?? '').slice(0, 60)}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {preview.errors?.length > 0 && (
                  <div className="preview-errors">
                    <h4>
                      <Icon name="alert" size={16} /> Ошибки в файле:
                    </h4>
                    <ul>
                      {preview.errors.slice(0, 5).map((er, i) => (
                        <li key={i}>
                          Строка {er.row}: {er.error}
                        </li>
                      ))}
                      {preview.errors.length > 5 && <li>…и ещё {preview.errors.length - 5}</li>}
                    </ul>
                  </div>
                )}

                <label className="bulk-check" style={{ margin: '0.75rem 0' }}>
                  <input
                    type="checkbox"
                    checked={upsert}
                    onChange={(e) => setUpsert(e.target.checked)}
                  />
                  Обновлять существующие товары по артикулу (upsert)
                </label>

                <div className="modal-actions">
                  <Button
                    variant="outline"
                    onClick={() => {
                      setPreview(null);
                      setSelectedFile(null);
                      setIsImported(false);
                    }}
                  >
                    <Icon name="chevron-left" size={16} /> Другой файл
                  </Button>
                  <Button
                    onClick={confirmFileImport}
                    disabled={loading || isImported || preview.valid_estimated === 0}
                    loading={loading || isImported}
                  >
                    {isImported ? (
                      <>
                        <Icon name="check" size={16} /> Импортировано
                      </>
                    ) : (
                      <>
                        <Icon name="import" size={16} /> Импортировать {preview.valid_estimated}
                      </>
                    )}
                  </Button>
                </div>
              </div>
            )}
          </>
        )}

        {/* ==================== Вкладки «API-ключ» / «YML-фид» ==================== */}
        {(importMethod === 'api' || importMethod === 'yml') && (
          <>
            <div className="modal-hint-box">
              <span className="hint-icon">
                <Icon name="info" size={18} />
              </span>
              <p>
                {hint}{' '}
                {!isDevKeyHints() && (
                  <Link to="/help" className="import-master-help-link">
                    Как найти ключ
                  </Link>
                )}
              </p>
            </div>
            <label className="form-label">
              {importMethod === 'yml' ? 'Ссылка на YML-фид' : 'Ключ API'}
            </label>
            <input
              className={`form-input ${keyError ? 'input-error' : ''}`}
              type="text"
              value={authKey}
              onChange={(e) => {
                setAuthKey(e.target.value);
                setKeyError('');
              }}
              placeholder={importMethod === 'yml' ? YML_PLACEHOLDER : KEY_PLACEHOLDER}
            />
            {keyError && <div className="input-error-message">{keyError}</div>}
            <div className="modal-actions">
              <Button variant="outline" onClick={requestClose}>
                Отмена
              </Button>
              <Button
                onClick={handleKeyImport}
                disabled={loading || isImported}
                loading={loading || isImported}
              >
                {isImported ? <Icon name="check" size={16} /> : <Icon name="import" size={16} />}
                {isImported ? 'Импортировано' : 'Импортировать'}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  );
};

export default ImportModal;
