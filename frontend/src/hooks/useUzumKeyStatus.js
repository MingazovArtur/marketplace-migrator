import { useQuery } from '@tanstack/react-query';

import * as uzumApi from '../api/uzum';

/* ТЗ 14.2: единый источник состояния BYO-ключа Uzum для всех встраиваемых
 * блоков (карточка подключения, write-панель, модалка выгрузки). queryKey
 * общий ['uzum-api-key'] — TanStack дедуплицирует запросы между блоками.
 *
 * Возвращает:
 *   disabled — контур выключен конфигурацией сервера (карточки не рендерим);
 *   hasKey   — ключ подключён;
 *   status   — active | paused | edit_denied | revoked | null;
 *   masked   — «••••1234» (наружу ключ никогда не выходит). */
export default function useUzumKeyStatus() {
  const query = useQuery({
    queryKey: ['uzum-api-key'],
    queryFn: uzumApi.getApiKeyInfo,
    staleTime: 30_000,
  });

  const disabled = !!query.data?.disabled;
  const info = query.data?.data ?? {};

  return {
    ...query,
    disabled,
    hasKey: !disabled && !!info.has_token,
    status: disabled ? null : info.status || null,
    masked: info.masked_last4 || null,
    info,
  };
}
