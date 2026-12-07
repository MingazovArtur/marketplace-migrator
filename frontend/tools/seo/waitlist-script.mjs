/* Артефакт /seo-waitlist.js (Коммит 16.1, Дельта 11.3 — consent-подписка).
 *
 * Модель та же, что у redirect-script.mjs: ЭТОТ файл — единственный источник
 * логики, build.mjs рендерит артефакт в frontend/public/seo-waitlist.js,
 * откуда его копирует vite в dist/ и раздаёт nginx с корня. Инлайн-скрипты
 * запрещены CSP (script-src 'self') — поэтому внешний файл с defer.
 *
 * Что делает: submit формы [data-pack-waitlist] → POST /api/public/waitlist
 * {email, consent, utm_campaign} — выделенный консент-эндпоинт (Дельта 11.3,
 * находка M2: email больше не ходит в аналитический beacon
 * /api/public/event). Чекбокс [name="consent"] обязателен; ошибки читаются
 * из конверта {error:{code}} — INVALID_EMAIL / CONSENT_REQUIRED /
 * RATE_LIMITED. Повторная отправка блокируется; любые ошибки не ломают
 * страницу. Дубль email — 200 идемпотентно, тот же текст успеха.
 */

export function renderWaitlistArtifact() {
  return `/* Артефакт сборки (node tools/seo/build.mjs из tools/seo/waitlist-script.mjs).
 * Не редактировать руками — правки в источнике + перегенерация. */
(function () {
  'use strict';

  var FORM_SEL = 'form[data-pack-waitlist]';
  var API = '/api/public/waitlist';
  var EMAIL_RE = /^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/;

  function note(form, text, ok) {
    var el = form.querySelector('[data-pack-note]');
    if (!el) return;
    el.textContent = text;
    el.setAttribute('data-ok', ok ? '1' : '0');
    el.hidden = false;
  }

  /* Человекочитаемые тексты по кодам конверта {error:{code}} (ТЗ 11.3);
   * неизвестный код — нейтральная фраза «попробуйте позже». */
  function messageFor(code) {
    if (code === 'INVALID_EMAIL') return 'Проверьте адрес — похоже, в нем опечатка.';
    if (code === 'CONSENT_REQUIRED') return 'Нужно согласие — отметьте чекбокс под формой.';
    if (code === 'RATE_LIMITED') return 'Слишком много попыток — попробуйте завтра.';
    return 'Не получилось отправить — попробуйте еще раз чуть позже.';
  }

  function onSubmit(e) {
    var form = e.target;
    if (!(form instanceof HTMLFormElement) || !form.matches(FORM_SEL)) return;
    e.preventDefault();

    var input = form.querySelector('input[name="email"]');
    var consent = form.querySelector('input[name="consent"]');
    var button = form.querySelector('button[type="submit"]');
    var email = (input && input.value ? input.value : '').trim().slice(0, 254);
    if (!EMAIL_RE.test(email)) {
      note(form, messageFor('INVALID_EMAIL'), false);
      if (input) input.focus();
      return;
    }

    /* Нативная валидация (required на чекбоксе) обычно не пускает сюда
     * несогласившегося — это вторая линия, как EMAIL_RE для адреса. */
    if (consent && !consent.checked) {
      note(form, messageFor('CONSENT_REQUIRED'), false);
      if (consent) consent.focus();
      return;
    }

    if (button) button.disabled = true;
    var body = { email: email, consent: true };
    var campaign = form.getAttribute('data-campaign');
    if (campaign) body.utm_campaign = campaign;

    fetch(API, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'omit',
      body: JSON.stringify(body),
    })
      .then(function (res) {
        /* 201 — создана, 200 — дубль (идемпотентно): текст успеха один. */
        if (res.status !== 200 && res.status !== 201) {
          return res
            .json()
            .catch(function () { return {}; })
            .then(function (data) {
              var code = data && data.error && data.error.code ? data.error.code : '';
              throw new Error(code || 'HTTP ' + res.status);
            });
        }
        return res.json();
      })
      .then(function () {
        note(form, 'Готово — сообщим о запуске платных пакетов на эту почту.', true);
        if (input) input.value = '';
      })
      .catch(function (err) {
        note(form, messageFor(String(err && err.message ? err.message : '')), false);
      })
      .then(function () {
        if (button) button.disabled = false;
      });
  }

  document.addEventListener('submit', onSubmit, false);
})();
`;
}
