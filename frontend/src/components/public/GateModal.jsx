import React from 'react';
import Button from '../common/Button';
import Icon from '../icons';

/**
 * S3 — GateModal (Коммит 4): гейт регистрации.
 *
 * Тизер: «скачать готовый файл» — бесплатно free_sku SKU + паков (без
 * оплаты); CTA открывает AuthModal в режиме регистрации (Коммит 5
 * свяжет её с claim-переносом). Фокус-трап и Esc — общая обёртка
 * modal-overlay (как у AuthModal), клавиатура: Enter на CTA.
 */

const PACK_LABEL = (p) => `${p.sku} SKU — ${p.price_rub.toLocaleString('ru-RU')} ₽`;

const GateModal = ({ isOpen, onClose, freeSku, packs, onRegister }) => {
  if (!isOpen) return null;

  return (
    <div
      className="modal-overlay"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Регистрация для скачивания файла"
    >
      <div className="modal modal-auth" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">
            <span style={{ color: 'var(--accent-primary)', display: 'inline-flex' }}>
              <Icon name="export" size={24} />
            </span>
            Осталось создать аккаунт
          </h2>
          <button type="button" className="close-btn" onClick={onClose} title="Закрыть">
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="pub-gate-body">
          <p style={{ marginTop: 0 }}>
            Файл переноса <strong>уже готов</strong> — зарегистрируйтесь, и мы:
          </p>
          <ol className="pub-gate-list">
            <li>перенесём все распознанные карточки в ваш аккаунт;</li>
            <li>
              отдадим готовый XLSX для кабинета площадки —{' '}
              <strong>бесплатно {freeSku} SKU</strong>, без карты;
            </li>
            <li>сохраним прогресс: недостающие поля дозаполните дефолтами.</li>
          </ol>

          {packs?.length > 0 && (
            <div className="pub-gate-packs">
              <div className="pub-gate-packs-title">Дальше — по потребности:</div>
              {packs.map((p) => (
                <span key={p.sku} className="gap-chip">
                  {PACK_LABEL(p)}
                </span>
              ))}
            </div>
          )}

          <div className="modal-actions">
            <Button type="button" onClick={onRegister}>
              Создать аккаунт и скачать
            </Button>
          </div>
          <p className="pub-gate-note">
            Регистрация — только email и пароль. Товары из демо перенесём автоматически.
          </p>
        </div>
      </div>
    </div>
  );
};

export default GateModal;
