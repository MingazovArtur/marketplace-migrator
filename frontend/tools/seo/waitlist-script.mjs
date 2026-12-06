/* Артефакт /seo-waitlist.js (Коммит 16.1) — обработчик pack-формы на /pricing.
 *
 * Модель та же, что у redirect-script.mjs: ЭТОТ файл — единственный источник
 * логики, build.mjs рендерит артефакт в frontend/public/seo-waitlist.js,
 * откуда его копирует vite в dist/ и раздаёт nginx с корня. Инлайн-скрипты
 * запрещены CSP (script-src 'self') — поэтому внешний файл с defer.
 *
 * Что делает: submit формы [data-pack-waitlist] → POST /api/public/event
 * {event: 'pack_waitlist', props: {email, utm_campaign}} (whitelist в
 * services/funnel.py, props ≤ 2 КБ) → замена формы на подтверждение.
 * Повторная отправка блокируется; любые ошибки не ломают страницу.
 */

export function renderWaitlistArtifact() {
  return `/* Артефакт сборки (node tools/seo/build.mjs из tools/seo/waitlist-script.mjs).
 * Не редактировать руками — правки в источнике + перегенерация. */
(function () {
  'use strict';

  var FORM_SEL = 'form[data-pack-waitlist]';
  var API = '/api/public/event';
  var EMAIL_RE = /^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/;

  function note(form, text, ok) {
    var el = form.querySelector('[data-pack-note]');
    if (!el) return;
    el.textContent = text;
    el.setAttribute('data-ok', ok ? '1' : '0');
    el.hidden = false;
  }

  function onSubmit(e) {
    var form = e.target;
    if (!(form instanceof HTMLFormElement) || !form.matches(FORM_SEL)) return;
    e.preventDefault();

    var input = form.querySelector('input[name="email"]');
    var button = form.querySelector('button[type="submit"]');
    var email = (input && input.value ? input.value : '').trim().slice(0, 254);
    if (!EMAIL_RE.test(email)) {
      note(form, 'Проверьте адрес — похоже, в нем опечатка.', false);
      if (input) input.focus();
      return;
    }

    if (button) button.disabled = true;
    var props = { email: email };
    var campaign = form.getAttribute('data-campaign');
    if (campaign) props.utm_campaign = campaign;

    fetch(API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'omit',
      body: JSON.stringify({ event: 'pack_waitlist', props: props }),
    })
      .then(function (res) {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        note(form, 'Готово — сообщим о запуске платных пакетов на эту почту.', true);
        if (input) input.value = '';
      })
      .catch(function () {
        note(form, 'Не получилось отправить — попробуйте еще раз чуть позже.', false);
      })
      .then(function () {
        if (button) button.disabled = false;
      });
  }

  document.addEventListener('submit', onSubmit, false);
})();
`;
}
