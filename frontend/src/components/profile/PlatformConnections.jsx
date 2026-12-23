import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';

import * as kaspiApi from '../../api/kaspi';
import UzumApiTokenCard from '../uzum/UzumApiTokenCard';

/* ТЗ 14.2: общий блок «Подключения площадок». Единое место, где пользователь
 * видит и подключает API-ключи площадок — без отдельных страниц и пунктов
 * меню. Два варианта: dropdown (профиль) и inline (модалка выгрузки, режим
 * «Обновить цены и остатки по API» без ухода на другую страницу).
 *
 * Реестр полос: uzum — полное управление ключом (UzumApiTokenCard);
 * kaspi — состояние + управление на существующей странице «Kaspi».
 * Будущие API-полосы добавляются сюда же — без новых меню. */
const KaspiConnectionCard = () => {
  const { data, isLoading } = useQuery({
    queryKey: ['kaspi-api-key'],
    queryFn: kaspiApi.getApiTokenInfo,
    staleTime: 30_000,
  });

  if (isLoading || data?.disabled) return null;
  const info = data?.data ?? {};

  return (
    <div className="card platform-connection-card compact" style={{ padding: '0.9rem 1rem' }}>
      <h3 style={{ margin: '0 0 0.4rem', fontSize: '1rem' }}>Kaspi</h3>
      <p style={{ margin: '0 0 0.5rem', color: '#4b5261', fontSize: '0.88rem' }}>
        {info.has_token
          ? `Токен подключён${info.masked_last4 ? ` (${info.masked_last4})` : ''} — прайс-листы и привязка карточек.`
          : 'Не подключено — прайс-листы и привязка карточек Kaspi.'}
      </p>
      <Link to="/kaspi" style={{ fontSize: '0.88rem', fontWeight: 600 }}>
        Открыть страницу Kaspi →
      </Link>
    </div>
  );
};

const PlatformConnections = ({ variant = 'dropdown', platforms = ['uzum', 'kaspi'], onNotify }) => (
  <div className={`platform-connections platform-connections--${variant}`}>
    {variant === 'dropdown' && <div className="profile-dd-title">Подключения площадок</div>}
    <div className="platform-connections-list">
      {platforms.includes('uzum') && (
        <UzumApiTokenCard onNotify={onNotify} compact={variant === 'dropdown'} />
      )}
      {platforms.includes('kaspi') && variant === 'dropdown' && <KaspiConnectionCard />}
    </div>
  </div>
);

export default PlatformConnections;
