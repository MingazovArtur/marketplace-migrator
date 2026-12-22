/* Страница «Uzum API» (Коммит 14, прод-бета): BYO-ключ, самодиагностика,
 * цены/остатки через API с dry-run и consent. Файловая .xlsm-полоса
 * остаётся резервом: при деградации контура тост честно на неё ссылается.
 */

import UzumApiTokenCard from '../components/uzum/UzumApiTokenCard';
import UzumWritePanel from '../components/uzum/UzumWritePanel';

const SUPPORT_LINK = 'mailto:support@example.com?subject=Uzum%20API%20(%D0%B1%D0%B5%D1%82%D0%B0)';

export default function UzumApiPage({ isAuthenticated, onOpenAuth, onNotify }) {
  return (
    <section style={{ maxWidth: 1100, margin: '0 auto', padding: '1.5rem 1rem 3rem' }}>
      <h1 style={{ fontSize: '1.6rem', margin: '0 0 0.4rem' }}>
        Uzum Seller API
        <span
          style={{
            display: 'inline-block',
            marginLeft: '0.6rem',
            padding: '0.15rem 0.6rem',
            borderRadius: 999,
            background: '#fef3c7',
            color: '#92400e',
            border: '1px solid #fcd34d',
            fontSize: '0.85rem',
            fontWeight: 700,
            verticalAlign: 'middle',
          }}
        >
          Бета
        </span>
      </h1>
      <p style={{ color: '#4b5261', margin: '0 0 1.25rem', fontSize: '0.95rem' }}>
        Синхронизация цен и остатков Uzum Market по вашему собственному ключу из
        кабинета («Ключи API»). Интеграция проверена контракт-тестами по официальной
        спецификации; живую проверку вы делаете сами (кнопка «Проверить ключ»),
        изменения — только через предпросмотр с подтверждением.{' '}
        <a href={SUPPORT_LINK}>Обратная связь приветствуется</a> — приложите время,
        метод и X-Request-Id из отчёта диагностики.
      </p>

      {!isAuthenticated ? (
        <div className="card" style={{ padding: '1.25rem 1.5rem' }}>
          <p style={{ margin: '0 0 0.75rem' }}>
            Управление ключом и отправка изменений доступны после входа: ключ
            шифруется и привязывается к вашему аккаунту.
          </p>
          <button
            type="button"
            onClick={onOpenAuth}
            style={{
              font: 'inherit',
              fontWeight: 600,
              padding: '0.5rem 1rem',
              borderRadius: 8,
              border: 'none',
              background: '#6366f1',
              color: '#fff',
              cursor: 'pointer',
            }}
          >
            Войти
          </button>
        </div>
      ) : (
        <>
          <UzumApiTokenCard onNotify={onNotify} />
          <UzumWritePanel onNotify={onNotify} />
        </>
      )}
    </section>
  );
}
