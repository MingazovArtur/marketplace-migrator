import React, { useEffect } from 'react';
import { Link } from 'react-router-dom';
import UploadZone from './UploadZone';
import ValueScreen from './ValueScreen';
import ColumnMapper from './ColumnMapper';
import GateModal from './GateModal';
import Button from '../common/Button';
import Icon from '../icons';
import { usePublicPreview } from '../../hooks/usePublicPreview';

/**
 * PublicDemoPage — анонимное демо своего файла (Коммит 4).
 *
 * Гостевой маршрут /demo (в проде /app/demo). Оркестрирует S0–S3 из
 * usePublicPreview:
 *   S0 upload → S1 parsing → S2 value (или S2m mapping) → S3 gate.
 *
 * Token — в sessionStorage (mm_pub_token): при монтировании с сохранённым
 * token восстанавливаем S2 (resume; 410 → тихий сброс в S0). Гейт
 * открывает AuthModal в режиме регистрации — сам claim-перенос после
 * авторизации делает эффект в App.jsx (Коммит 5).
 */
const PublicDemoPage = ({ onOpenAuth, onDemoTour }) => {
  const { stage, config, payload, error, busy, gateOpen, actions } = usePublicPreview();

  /* Resume: вошли на /demo с живым token → сразу S2 */
  useEffect(() => {
    actions.resume();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* Коммит 10 (Uzum): заход с SEO-страницы по waitlist-кнопке
   * (?utm_campaign=…&waitlist=uzum) — фиксируем спрос на «перенос под ключ».
   * Beacon fire-and-forget: отказ сети/бэкенда молча игнорируем. */
  useEffect(() => {
    try {
      const params = new URLSearchParams(window.location.search);
      if (params.get('waitlist') === 'uzum') {
        import('../../api/public')
          .then(({ publicApi }) =>
            publicApi.sendEvent('uzum_waitlist', {
              props: { utm_campaign: params.get('utm_campaign') || '' },
            }),
          )
          .catch(() => {});
      }
    } catch {
      /* нет URLSearchParams (старый браузер) — не метрика */
    }
  }, []);

  return (
    <div className="pub-demo-page">
      {/* S1 parsing: прогресс + расшифровка кодов ошибок */}
      {stage === 'parsing' && (
        <div className="card pub-demo-card">
          <div className="loading-spinner">
            <div className="spinner" />
            <p style={{ color: 'var(--text-secondary)' }}>Разбираем файл…</p>
          </div>
          {error && error.fatal === false && (
            <div className="alert alert-error" style={{ marginTop: '1rem' }}>
              <div>{error.message}</div>
              <Button variant="outline" onClick={actions.clearError}>
                Понятно
              </Button>
            </div>
          )}
        </div>
      )}

      {/* S1 таблица кодов (справочная, свёрнута в текст ошибки) */}
      {stage === 'parsing' && !error && (
        <p className="pub-parsing-hint">
          Проверяем формат, распознаём площадку, валидируем карточки. Обычно занимает пару секунд.
        </p>
      )}

      {/* S0 */}
      {stage === 'upload' && (
        <>
          <UploadZone
            config={config}
            onUpload={actions.upload}
            onDemoTour={onDemoTour}
            error={error}
            onClearError={actions.clearError}
          />
          <p className="pub-demo-backlink">
            <Link to="/" className="pub-link-btn">
              ← На главную
            </Link>
          </p>
        </>
      )}

      {/* S2m: unknown-шаблон → мастер маппинга */}
      {stage === 'mapping' && (
        <ColumnMapper
          payload={payload}
          busy={busy}
          error={error}
          onSubmit={actions.applyColumnMap}
          onReset={actions.reset}
        />
      )}

      {/* S2 */}
      {stage === 'value' && (
        <ValueScreen
          payload={payload}
          config={config}
          busy={busy}
          error={error}
          onChangeTarget={actions.changeTarget}
          onOpenGate={actions.openGate}
          onReset={actions.reset}
        />
      )}

      {/* S3: гейт поверх S2 */}
      <GateModal
        isOpen={gateOpen}
        onClose={actions.closeGate}
        freeSku={payload?.gate?.free_sku ?? config?.free_sku ?? 10}
        packs={payload?.gate?.packs ?? config?.packs_teaser ?? []}
        onRegister={() => {
          actions.closeGate();
          onOpenAuth('register');
        }}
      />

      {/* Тихая ошибка ValueScreen (смена цели/маппинг) уже показана в S2;
           сюда падают только неожиданные — логируем визуально */}
      {stage === 'value' && error && !busy && (
        <div className="pub-demo-footer" role="status">
          <Icon name="warning" size={16} /> {error.message}
        </div>
      )}
    </div>
  );
};

export default PublicDemoPage;
