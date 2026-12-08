/* Настройки синхронизации Kaspi (Коммит 15) — блок в профиле.
 *
 * Всё opt-in: расписание (daily/weekly) выключено по умолчанию, Telegram —
 * только со своим chat_id и согласием, auto-commit — отдельный явный
 * consent и честная пометка «недоступно» (создание карточек Kaspi —
 * модерация до 3 раб. дней, авто-выгрузки цен/остатков в API Kaspi нет).
 */

import { useEffect, useState } from 'react';

import { getSyncSettings, putSyncSettings } from '../../api/sync';

const label = { fontSize: '0.86rem', display: 'block', marginBottom: '0.35rem', color: '#4b5261' };
const input = { font: 'inherit', fontSize: '0.86rem', padding: '0.35rem 0.5rem', border: '1px solid #cfd4e0', borderRadius: 6, width: '100%' };

export default function SyncSettingsBlock({ onNotify }) {
  const [state, setState] = useState(null);
  const [busy, setBusy] = useState(false);
  const [tgChat, setTgChat] = useState('');
  const [tgConsent, setTgConsent] = useState(false);
  const [autoConsent, setAutoConsent] = useState(false);

  useEffect(() => {
    getSyncSettings()
      .then((res) => {
        if (!res.ok) return;
        const kaspi = res.data.items?.find((s) => s.platform === 'kaspi');
        if (kaspi) {
          setState(kaspi);
          setTgChat(kaspi.tg_chat_id || '');
        }
      })
      .catch(() => {});
  }, []);

  if (!state) return null; // настройки недоступны — блок не рендерим

  const save = async (patch) => {
    setBusy(true);
    const res = await putSyncSettings({
      platform: 'kaspi',
      preset: patch.preset ?? state.preset,
      enabled: patch.enabled ?? state.enabled,
      auto_commit: patch.auto_commit ?? state.auto_commit,
      auto_commit_consent: patch.auto_commit_consent ?? autoConsent,
      tg_chat_id: 'tg_chat_id' in patch ? patch.tg_chat_id : tgChat || null,
      tg_consent: patch.tg_consent ?? (tgConsent || Boolean(tgChat && state.tg_enabled)),
    });
    setBusy(false);
    if (!res.ok) return onNotify?.(res.error);
    setState(res.data);
    onNotify?.('Настройки синхронизации сохранены');
  };

  return (
    <div className="profile-dd-section">
      <div className="profile-dd-title">Синхронизация Kaspi</div>

      <label style={{ ...label, display: 'flex', gap: '0.4rem', alignItems: 'center', cursor: 'pointer' }}>
        <input
          type="checkbox"
          checked={state.enabled}
          disabled={busy}
          onChange={(e) => save({ enabled: e.target.checked })}
        />
        Собирать прайс-лист автоматически ({state.preset === 'weekly' ? 'по понедельникам' : 'ежедневно'})
      </label>

      {state.enabled && (
        <div style={{ marginBottom: '0.4rem' }}>
          <select
            style={input}
            value={state.preset}
            disabled={busy}
            onChange={(e) => save({ preset: e.target.value })}
          >
            <option value="daily">Ежедневно</option>
            <option value="weekly">Раз в неделю (понедельник)</option>
          </select>
        </div>
      )}

      {state.enabled && (
        <span className="profile-dd-desc" style={{ display: 'block', marginBottom: '0.5rem', fontSize: '0.78rem' }}>
          Полный прайс-лист (merge со снапшотом каталога) + ссылка на файл.
          Снапшот старше 24 ч — сборка пропускается с уведомлением.
        </span>
      )}

      <label style={{ ...label, display: 'flex', gap: '0.4rem', alignItems: 'center', cursor: 'pointer' }}>
        <input
          type="checkbox"
          checked={Boolean(tgChat) && (tgConsent || state.tg_enabled)}
          disabled={busy || !tgChat}
          onChange={(e) => {
            setTgConsent(e.target.checked);
            save({ tg_consent: e.target.checked });
          }}
        />
        Уведомления в Telegram
      </label>
      <input
        style={{ ...input, marginBottom: '0.35rem' }}
        value={tgChat}
        placeholder="chat_id (узнать: @userinfobot)"
        onChange={(e) => setTgChat(e.target.value)}
        onBlur={() => tgChat !== (state.tg_chat_id || '') && save({ tg_chat_id: tgChat })}
      />

      <label style={{ ...label, display: 'flex', gap: '0.4rem', alignItems: 'center', cursor: 'pointer' }}>
        <input
          type="checkbox"
          checked={state.auto_commit}
          disabled={busy || !autoConsent || !state.auto_commit_available}
          onChange={(e) => save({ auto_commit: e.target.checked, auto_commit_consent: autoConsent })}
        />
        Авто-публикация изменений
      </label>
      <label style={{ ...label, display: 'flex', gap: '0.4rem', alignItems: 'flex-start', cursor: 'pointer', fontSize: '0.78rem' }}>
        <input
          type="checkbox"
          checked={autoConsent}
          onChange={(e) => setAutoConsent(e.target.checked)}
        />
        <span>
          Согласен на автоматическую публикацию изменений без подтверждения.
          {!state.auto_commit_available && (
            <em style={{ color: 'var(--warning, #f59e0b)' }}>
              {' '}Пока недоступно: API Kaspi не публикует цены/остатки (только
              прайс-лист), создание карточек — модерация до 3 раб. дней.
              Настройка сохранится на будущее.
            </em>
          )}
        </span>
      </label>
    </div>
  );
}
