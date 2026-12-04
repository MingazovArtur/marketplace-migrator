import React, { useCallback, useRef, useState } from 'react';
import Button from '../common/Button';
import Icon from '../icons';
import { publicApi } from '../../api/public';

/**
 * S0 — зона загрузки анонимного демо (Коммит 4).
 *
 * Drag-drop + input(.xlsx,.csv), клиентские предпроверки (≤5 МБ,
 * расширение) — до похода на сервер; селектор площадки для «Скачать
 * пример» (эталонные sample-файлы гарантированно проходят парсер);
 * ссылка «Демо-тур» — существующий демо-вход без своего файла.
 */

const MAX_MB = 5; // дубликат серверного PUBLIC_MAX_FILE_SIZE_MB (предпроверка)
const ACCEPT = '.xlsx,.csv';

const PLATFORM_LABELS = {
  ozon: 'Ozon',
  wildberries: 'Wildberries',
  yandex: 'Яндекс Маркет',
  magnit: 'Магнит Маркет',
};

const UploadZone = ({ config, onUpload, onDemoTour, error, onClearError }) => {
  const inputRef = useRef(null);
  const [dragOver, setDragOver] = useState(false);
  const [localError, setLocalError] = useState('');
  const [samplePlatform, setSamplePlatform] = useState('ozon');
  const [target, setTarget] = useState('ozon');

  const platforms = config?.platforms?.length
    ? config.platforms
    : [
        { id: 'ozon', name: 'Ozon', color: '#005bff' },
        { id: 'wildberries', name: 'Wildberries', color: '#cb11ab' },
        { id: 'yandex', name: 'Яндекс Маркет', color: '#fc3f1d' },
        { id: 'magnit', name: 'Магнит Маркет', color: '#e31e24' },
      ];

  const maxMb = config?.limits?.max_file_size_mb || MAX_MB;

  const validate = useCallback(
    (file) => {
      const ext = (file.name.split('.').pop() || '').toLowerCase();
      if (!['xlsx', 'csv'].includes(ext)) {
        return `Поддерживаются только .xlsx и .csv — получил «.${ext}». Выгрузку скачивают в кабинете площадки.`;
      }
      if (file.size > maxMb * 1024 * 1024) {
        return `Файл ${Math.round(file.size / 1024 / 1024)} МБ — больше лимита демо (${maxMb} МБ).`;
      }
      if (file.size === 0) {
        return 'Файл пустой — проверьте, тот ли скачали.';
      }
      return '';
    },
    [maxMb],
  );

  const handleFile = useCallback(
    (file) => {
      setLocalError('');
      if (onClearError) onClearError();
      if (!file) return;
      const problem = validate(file);
      if (problem) {
        setLocalError(problem);
        return;
      }
      onUpload(file, target);
    },
    [onClearError, onUpload, target, validate],
  );

  const onDrop = useCallback(
    (e) => {
      e.preventDefault();
      setDragOver(false);
      handleFile(e.dataTransfer.files?.[0]);
    },
    [handleFile],
  );

  const shownError = localError || (error?.fatal === false ? null : error?.message) || '';
  const retryableError = !localError && error?.fatal === false ? error : null;

  return (
    <section className="card pub-demo-card" aria-label="Загрузка файла для демо">
      <div className="pub-demo-head">
        <h2 className="header-title">Демо: перенесите свои товары</h2>
        <p className="header-subtitle">
          Загрузите выгрузку из кабинета маркетплейса — покажем, что получится на целевой площадке.
          Без регистрации.
        </p>
      </div>

      {/* Целевая площадка: куда переносим */}
      <div className="pub-demo-target">
        <label className="form-label" htmlFor="pub-target">
          Куда переносим
        </label>
        <select
          id="pub-target"
          className="form-input"
          value={target}
          onChange={(e) => setTarget(e.target.value)}
          style={{ maxWidth: 280 }}
        >
          {platforms.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
            </option>
          ))}
        </select>
      </div>

      <div
        className={`pub-dropzone ${dragOver ? 'pub-dropzone-over' : ''}`}
        role="button"
        tabIndex={0}
        aria-label="Перетащите файл сюда или нажмите, чтобы выбрать"
        onClick={() => inputRef.current?.click()}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') inputRef.current?.click();
        }}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={onDrop}
      >
        <div className="pub-dropzone-icon">
          <Icon name="import" size={44} />
        </div>
        <p className="pub-dropzone-title">Перетащите файл выгрузки сюда</p>
        <p className="pub-dropzone-hint">
          или нажмите, чтобы выбрать · .xlsx / .csv · до {maxMb} МБ · до{' '}
          {config?.limits?.max_rows ?? 50} строк
        </p>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          hidden
          onChange={(e) => {
            handleFile(e.target.files?.[0]);
            e.target.value = ''; // повторный выбор того же файла
          }}
        />
      </div>

      {(shownError || retryableError) && (
        <div className="alert alert-error pub-demo-error" role="alert">
          <div>
            {shownError || retryableError?.message}
            {retryableError?.retryAfter ? (
              <span className="pub-retry-note">
                {' '}
                (повтор через ~{Math.ceil(retryableError.retryAfter / 60)} мин)
              </span>
            ) : null}
          </div>
          {retryableError && (
            <Button
              variant="outline"
              onClick={() => (onClearError ? onClearError() : null)}
              style={{ whiteSpace: 'nowrap' }}
            >
              Понятно
            </Button>
          )}
        </div>
      )}

      <div className="pub-demo-actions">
        <Button onClick={() => inputRef.current?.click()}>
          <Icon name="export" size={16} /> Загрузить файл
        </Button>
        <div className="pub-sample">
          <label className="form-label" htmlFor="pub-sample-platform">
            Нет выгрузки под рукой?
          </label>
          <div className="pub-sample-row">
            <select
              id="pub-sample-platform"
              className="form-input"
              value={samplePlatform}
              onChange={(e) => setSamplePlatform(e.target.value)}
            >
              {(config?.sample_platforms?.length
                ? config.sample_platforms
                : ['ozon', 'wildberries', 'yandex', 'magnit']
              ).map((id) => (
                <option key={id} value={id}>
                  {PLATFORM_LABELS[id] || id}
                </option>
              ))}
            </select>
            <a className="btn btn-outline" href={publicApi.sampleUrl(samplePlatform)} download>
              Скачать пример
            </a>
          </div>
        </div>
      </div>

      <div className="pub-demo-footer">
        <span>
          Файл хранится {config?.limits?.ttl_hours ?? 24} ч и удаляется, фото не скачиваются —{' '}
          <a href="/privacy" target="_blank" rel="noopener noreferrer">
            политика конфиденциальности
          </a>
        </span>
        <button type="button" className="pub-link-btn" onClick={onDemoTour}>
          Демо-тур без своего файла →
        </button>
      </div>
    </section>
  );
};

export default UploadZone;
