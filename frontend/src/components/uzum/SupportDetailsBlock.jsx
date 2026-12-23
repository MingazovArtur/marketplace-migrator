import { useState } from 'react';

import { buildFeedbackTicket } from '../../api/uzum';

/* ТЗ 14.2: технические детали (X-Request-Id, код ответа, время, задержки)
 * живут ТОЛЬКО в этом свёрнутом блоке — в основном тексте пользователя их
 * нет. Файл — единственное место пользовательских компонентов Uzum, где
 * литерал X-Request-Id разрешён (гейт tools/check-uzum-plain-copy.mjs).
 * Вызывающий код передаёт ЗНАЧЕНИЯ (requestId, httpStatus, …) и никогда не
 * пишет технические строки сам. */
const SupportDetailsBlock = ({
  items = [],
  requestId = null,
  requestIds = null,
  method = null,
  url = null,
  httpStatus = null,
  shopId = null,
} = {}) => {
  const [copied, setCopied] = useState(false);

  const ids = requestIds ?? (requestId ? [requestId] : []);
  const allItems = [
    ...items,
    ...(ids.length ? [{ label: 'X-Request-Id', value: ids.join(', ') }] : []),
  ];
  if (!allItems.length) return null;

  const ticket = buildFeedbackTicket({
    method,
    url,
    status: httpStatus,
    requestId: ids[0] ?? null,
    shopId,
  });

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(ticket);
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch {
      setCopied(false);
    }
  };

  return (
    <details className="support-details">
      <summary>Детали для поддержки</summary>
      <p className="support-details-note">
        Если что-то пошло не так — напишите нам, детали скопируются кнопкой.
      </p>
      <ul className="support-details-list">
        {allItems.map((it) => (
          <li key={it.label}>
            {it.label}: {it.value ?? '—'}
          </li>
        ))}
      </ul>
      <button type="button" className="support-details-copy" onClick={onCopy}>
        {copied ? 'Скопировано' : 'Скопировать для тикета'}
      </button>
    </details>
  );
};

export default SupportDetailsBlock;
