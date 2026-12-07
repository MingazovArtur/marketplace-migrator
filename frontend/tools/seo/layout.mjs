/* Шаблон статических SEO-страниц (Round 38, коммит 1 «SEO-инфра»;
 * Коммит 6 — контент-матрица: блоки section/faq/attr_table/links,
 * FAQPage JSON-LD, футер со статическими legal/help/pricing).
 *
 * Без React и без id="root": индексируемый маркетинг-корень сайта.
 * Вызывается только из build.mjs.
 *
 * Redirect-скрипт (ревью Коммита 2, I3): подключается ВНЕШНИМ тегом
 * <script src="/legacy-redirect.js"> — это артефакт генерации из
 * redirect-map.json (tools/seo/redirect-script.mjs), лежит в корне
 * dist-seo/ и раздаётся с корня сайта. Тег — первый в <head>:
 * редирект обязан сработать до любых других ресурсов.
 */

export const SITE_NAME = 'Marketplace Migrator';

/* Футер — общий каркас всех страниц. Коммит 6: legal/help переехали
 * из SPA (/app/…) на статические страницы корня, добавлен /pricing. */
export const FOOTER = {
  links: [
    { href: '/pricing', label: 'Тарифы' },
    { href: '/help', label: 'Справка' },
    { href: '/privacy', label: 'Политика конфиденциальности' },
    { href: '/terms', label: 'Пользовательское соглашение' },
  ],
  telegram: '',
  email: '',
};

const CSS = `
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
  color: #1f2430;
  background: #fff;
  font-size: 16px;
  line-height: 1.6;
}
a { color: #6366f1; }
.site-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  max-width: 980px;
  margin: 0 auto;
  padding: 1rem 1.5rem;
}
.site-header .brand { font-weight: 700; color: #1f2430; text-decoration: none; }
.site-header .header-cta { text-decoration: none; font-size: 0.95rem; font-weight: 600; }
main { max-width: 980px; margin: 0 auto; padding: 0 1.5rem; }
.hero { text-align: center; padding: 3rem 0 1rem; }
.hero h1 {
  font-size: clamp(1.7rem, 4vw, 2.4rem);
  line-height: 1.25;
  margin: 0 0 0.75rem;
}
.hero .lead, .notfound .lead {
  color: #4b5261;
  font-size: 1.05rem;
  max-width: 680px;
  margin: 0 auto;
}
.steps { padding: 2rem 0; }
.steps h2 { text-align: center; margin: 0 0 0.35rem; font-size: 1.5rem; }
.steps-lead { text-align: center; color: #4b5261; margin: 0 0 1.75rem; }
.steps ol {
  list-style: none;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 1rem;
  margin: 0;
  padding: 0;
}
.steps li {
  border: 1px solid #e3e6ee;
  border-radius: 12px;
  padding: 1.25rem;
  position: relative;
  background: #f8f9fc;
  text-align: center;
  margin-top: 0.75rem;
}
.step-num {
  position: absolute;
  top: -0.85rem;
  left: 50%;
  transform: translateX(-50%);
  width: 1.7rem;
  height: 1.7rem;
  border-radius: 50%;
  background: #6366f1;
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 0.85rem;
  font-weight: 600;
}
.steps li h3 { margin: 0 0 0.4rem; font-size: 1.02rem; }
.steps li p { margin: 0; color: #4b5261; font-size: 0.92rem; }
.cta { text-align: center; padding: 2.5rem 0 1rem; }
.cta p { color: #4b5261; margin: 0 0 1rem; }
.cta-btn {
  display: inline-block;
  background: #6366f1;
  color: #fff;
  text-decoration: none;
  padding: 0.7rem 1.4rem;
  border-radius: 8px;
  font-weight: 600;
}
.cta-btn.secondary {
  background: #fff;
  color: #6366f1;
  border: 1px solid #6366f1;
  margin-left: 0.5rem;
}
.notfound { text-align: center; padding: 4rem 0; }
.notfound h1 { font-size: 1.8rem; margin: 0 0 0.75rem; }
.notfound .links { margin-top: 1.5rem; }
.site-footer {
  max-width: 980px;
  margin: 2.5rem auto 0;
  padding: 1.25rem 1.5rem;
  border-top: 1px solid #e3e6ee;
  display: flex;
  flex-wrap: wrap;
  gap: 1rem 1.5rem;
  justify-content: center;
  font-size: 0.88rem;
}
.site-footer a { color: #4b5261; text-decoration: none; }
.site-footer a:hover { color: #6366f1; }
.site-footer .sep { color: #c3c8d4; }

/* Коммит 6: текстовая секция */
.section { padding: 1.25rem 0; }
.section h2 { font-size: 1.35rem; margin: 0 0 0.6rem; }
.section p { margin: 0 0 0.75rem; color: #2a3040; }
.section ul { margin: 0.25rem 0 0.75rem; padding-left: 1.35rem; color: #2a3040; }
.section li { margin-bottom: 0.3rem; }

/* Коммит 6: FAQ — details/summary (доступно без JS, индексируется) */
.faq { padding: 1.25rem 0; }
.faq h2 { font-size: 1.35rem; margin: 0 0 0.75rem; }
.faq details {
  border: 1px solid #e3e6ee;
  border-radius: 10px;
  background: #f8f9fc;
  margin-bottom: 0.6rem;
  padding: 0.85rem 1.1rem;
}
.faq summary { cursor: pointer; font-weight: 600; font-size: 1rem; }
.faq details p { margin: 0.6rem 0 0; color: #4b5261; font-size: 0.95rem; }

/* Коммит 6: таблица обязательных атрибутов (из снапшота content/seo/attrs) */
.attr-table { padding: 1.25rem 0; }
.attr-table h2 { font-size: 1.35rem; margin: 0 0 0.4rem; }
.attr-table .lead { color: #4b5261; margin: 0 0 1rem; }
.attr-table table { width: 100%; border-collapse: collapse; font-size: 0.93rem; }
.attr-table th, .attr-table td {
  text-align: left;
  padding: 0.55rem 0.7rem;
  border-bottom: 1px solid #e3e6ee;
  vertical-align: top;
}
.attr-table th { background: #f8f9fc; }
.attr-table td:first-child { font-weight: 600; white-space: nowrap; }
.attr-table .hint { color: #4b5261; font-size: 0.86rem; }
.attr-table .cats { margin-top: 1.25rem; }
.attr-table .cats h3 { font-size: 1.05rem; margin: 0 0 0.5rem; }
.attr-table .cats ul { margin: 0 0 0.9rem; padding-left: 1.35rem; color: #2a3040; }

/* Коммит 6: перелинковка направлений */
.links-block { padding: 1.25rem 0 1.75rem; }
.links-block h2 { font-size: 1.25rem; margin: 0 0 0.6rem; }
.links-block ul { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 0.6rem; }
.links-block a {
  display: block;
  border: 1px solid #e3e6ee;
  border-radius: 10px;
  padding: 0.7rem 0.95rem;
  text-decoration: none;
  font-weight: 600;
  font-size: 0.95rem;
}
.links-block a:hover { border-color: #6366f1; }
.links-block .note { display: block; font-weight: 400; color: #4b5261; font-size: 0.85rem; margin-top: 0.15rem; }

/* Коммит 10 (Uzum): waitlist «перенос под ключ» — спрос измеряем beacon-ом */
.waitlist { padding: 1.25rem 0; }
.waitlist .box {
  border: 1px solid #ddd4ff;
  background: #f6f2ff;
  border-radius: 12px;
  padding: 1.25rem 1.4rem;
  display: flex;
  flex-wrap: wrap;
  gap: 1rem;
  align-items: center;
  justify-content: space-between;
}
.waitlist .box p { margin: 0; color: #2a3040; }
.waitlist .box .sub { color: #4b5261; font-size: 0.9rem; margin-top: 0.2rem; }
.waitlist .cta-btn { background: #7000ff; white-space: nowrap; }

/* Коммит 16.1: pack-waitlist на /pricing — форма email (обработчик — внешний
 * артефакт /seo-waitlist.js, инлайн-JS запрещён CSP script-src 'self') */
.waitlist .pack-form {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
  align-items: center;
}
.waitlist .pack-form input[type='email'] {
  font: inherit;
  padding: 0.65rem 0.9rem;
  border: 1px solid #cfc6ea;
  border-radius: 10px;
  min-width: 240px;
  background: #fff;
  color: #1f2430;
}
/* Дельта 11.3: чекбокс согласия — подписка осознанная, без него сервер
 * отвечает 400 CONSENT_REQUIRED; ссылка на /privacy — публичная политика
 * 152-ФЗ (состав данных, сроки, права). */
.waitlist .pack-consent {
  flex-basis: 100%;
  display: flex;
  gap: 0.45rem;
  align-items: flex-start;
  font-size: 0.85rem;
  line-height: 1.35;
  color: #4b5261;
  cursor: pointer;
}
.waitlist .pack-consent input[type='checkbox'] {
  margin: 0.15rem 0 0;
  accent-color: #7000ff;
  flex: none;
}
.waitlist .pack-consent a { color: #5b21b6; }
.waitlist .pack-note { flex-basis: 100%; margin: 0.35rem 0 0; font-size: 0.9rem; color: #4b5261; }
.waitlist .pack-note[data-ok='1'] { color: #0a7d33; font-weight: 600; }
.waitlist .pack-note[data-ok='0'] { color: #b3261e; }
`;

const esc = (s) =>
  String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

function renderBlock(block, page, ctx) {
  switch (block.type) {
    case 'hero':
      return `      <section class="hero">
        <h1>${esc(page.h1)}</h1>
        <p class="lead">${esc(block.lead)}</p>
      </section>`;
    case 'steps': {
      const items = block.steps
        .map(
          (s, i) => `        <li>
          <span class="step-num" aria-hidden="true">${i + 1}</span>
          <h3>${esc(s.title)}</h3>
          <p>${esc(s.text)}</p>
        </li>`,
        )
        .join('\n');
      return `      <section class="steps">
        <h2>${esc(block.heading)}</h2>
        <p class="steps-lead">${esc(block.lead)}</p>
        <ol>
${items}
        </ol>
      </section>`;
    }
    case 'cta':
      return `      <section class="cta">
        <p>${esc(block.text)}</p>
        <a class="cta-btn" href="${esc(block.action.href)}">${esc(block.action.label)}</a>${
          block.secondary
            ? `\n        <a class="cta-btn secondary" href="${esc(block.secondary.href)}">${esc(block.secondary.label)}</a>`
            : ''
        }
      </section>`;
    case 'section': {
      const paras = (Array.isArray(block.text) ? block.text : [block.text])
        .map((p) => `        <p>${esc(p)}</p>`)
        .join('\n');
      const bullets = block.bullets
        ? `        <ul>\n${block.bullets.map((b) => `          <li>${esc(b)}</li>`).join('\n')}\n        </ul>`
        : '';
      return `      <section class="section">
        <h2>${esc(block.heading)}</h2>
${paras}
${bullets}
      </section>`;
    }
    case 'faq': {
      const items = block.items
        .map(
          (it) => `        <details>
          <summary>${esc(it.q)}</summary>
          <p>${esc(it.a)}</p>
        </details>`,
        )
        .join('\n');
      return `      <section class="faq">
        <h2>${esc(block.heading)}</h2>
${items}
      </section>`;
    }
    case 'attr_table': {
      const snapshot = ctx.attrs?.[block.platform];
      if (!snapshot) {
        throw new Error(
          `pages.json[${page.slug || 'главная'}]: attr_table для «${block.platform}» — ` +
            `нет снапшота content/seo/attrs/${block.platform}.json ` +
            `(сгенерируйте: cd backend && python tools/dump_seo_attrs.py)`,
        );
      }
      const rows = snapshot.base_required
        .map(
          (r) => `          <tr>
            <td>${esc(r.name)}</td>
            <td class="hint">${esc(r.hint || '')}</td>
          </tr>`,
        )
        .join('\n');
      const cats = (snapshot.categories || [])
        .map(
          (c) => `          <h3>${esc(c.category)}</h3>
          <ul>
${[...(c.required_fields || []), ...(c.required_attributes || [])]
  .slice(0, 12)
  .map((f) => `            <li>${esc(f)}</li>`)
  .join('\n')}
          </ul>`,
        )
        .join('\n');
      return `      <section class="attr-table">
        <h2>${esc(block.heading)}</h2>
        <p class="lead">${esc(block.lead)}</p>
        <table>
          <thead>
            <tr><th>Поле</th><th>Что указать</th></tr>
          </thead>
          <tbody>
${rows}
          </tbody>
        </table>
${cats ? `        <div class="cats">\n${cats}\n        </div>` : ''}
      </section>`;
    }
    case 'links': {
      const items = block.items
        .map(
          (l) => `          <li>
            <a href="${esc(l.href)}">${esc(l.label)}${l.note ? `<span class="note">${esc(l.note)}</span>` : ''}</a>
          </li>`,
        )
        .join('\n');
      return `      <section class="links-block">
        <h2>${esc(block.heading)}</h2>
        <ul>
${items}
        </ul>
      </section>`;
    }
    /* Коммит 10 (Uzum): waitlist «перенос под ключ». Кнопка ведёт в демо с
     * utm_campaign + waitlist=uzum — лендинг демо шлёт beacon uzum_waitlist
     * (whitelist в services/funnel.py) — спрос виден в админке воронки. */
    case 'waitlist': {
      const slug = esc(block.campaign || page.slug || '');
      const href = `/app/demo?utm_source=seo&utm_campaign=${slug}&waitlist=uzum`;
      return `      <section class="waitlist">
        <div class="box">
          <div>
            <p><strong>${esc(block.text)}</strong></p>
            <p class="sub">${esc(block.sub || 'Оставьте заявку в демо — вернёмся с предложением.')}</p>
          </div>
          <a class="cta-btn" href="${esc(href)}">${esc(block.action || 'Нужен перенос под ключ')}</a>
        </div>
      </section>`;
    }
    /* Коммит 16.1: pack-waitlist с формой email. Отправка — внешний
     * артефакт /seo-waitlist.js (генерация в build.mjs из
     * tools/seo/waitlist-script.mjs): CSP script-src 'self' запрещает
     * инлайн-обработчики, поэтому форма сама ничего не шлёт.
     * Дельта 11.3 (M2): подписка — на выделенный консент-эндпоинт
     * POST /api/public/waitlist (waitlist_signups + consent_at),
     * email в аналитический beacon больше не ходит. */
    case 'pack_form': {
      const campaign = esc(block.campaign || page.slug || '');
      /* Дельта 11.2: id="waitlist" — глубокие ссылки /pricing#waitlist
       * скролляют к форме (анкер для CTA с посадочных и из SPA). */
      return `      <section class="waitlist" id="waitlist">
        <div class="box">
          <div>
            <p><strong>${esc(block.text)}</strong></p>
            <p class="sub">${esc(block.sub || '')}</p>
          </div>
          <form class="pack-form" data-pack-waitlist data-campaign="${campaign}" action="#" method="post">
            <input
              type="email"
              name="email"
              required
              maxlength="254"
              autocomplete="email"
              placeholder="ваша@почта.ru"
              aria-label="Email для связи о пакетах"
            />
            <button type="submit" class="cta-btn">${esc(block.action || 'Сообщить о пакетах')}</button>
            <label class="pack-consent">
              <input type="checkbox" name="consent" required />
              <span>Согласен на обработку email, чтобы узнать о запуске платных пакетов, — <a href="/privacy">политика конфиденциальности</a>.</span>
            </label>
          </form>
          <p class="pack-note" data-pack-note hidden></p>
          <noscript>
            <p class="sub">JavaScript выключен — напишите нам, перейдя в <a href="/app/constructor">конструктор карточек</a>, и мы свяжемся с вами.</p>
          </noscript>
        </div>
      </section>`;
    }
    case 'notfound': {
      const links = block.links
        .map(
          (l, i) =>
            `${i === 0 ? '' : '        '}<a class="cta-btn${i === 0 ? '' : ' secondary'}" href="${esc(l.href)}">${esc(l.label)}</a>`,
        )
        .join('\n');
      return `      <section class="notfound">
        <h1>${esc(page.h1)}</h1>
        <p class="lead">${esc(block.text)}</p>
        <p class="links">
${links}
        </p>
      </section>`;
    }
    default:
      throw new Error(`pages.json: неизвестный тип блока «${block.type}»`);
  }
}

function renderFooter() {
  const links = FOOTER.links
    .map((l) => `      <a href="${esc(l.href)}">${esc(l.label)}</a>`)
    .join('\n');
  const contacts = [
    FOOTER.telegram ? `      <a href="${esc(FOOTER.telegram)}" rel="noopener">Telegram</a>` : '',
    FOOTER.email ? `      <a href="mailto:${esc(FOOTER.email)}">${esc(FOOTER.email)}</a>` : '',
  ]
    .filter(Boolean)
    .join('\n');
  return `    <footer class="site-footer">
${links}
${contacts}
    </footer>`;
}

/* FAQPage JSON-LD (Коммит 6): собирается из faq-блока страницы. */
function faqJsonLd(page) {
  const faq = (page.blocks || []).find((b) => b.type === 'faq');
  if (!faq) return null;
  return {
    '@type': 'FAQPage',
    mainEntity: faq.items.map((it) => ({
      '@type': 'Question',
      name: it.q,
      acceptedAnswer: { '@type': 'Answer', text: it.a },
    })),
  };
}

/* HowTo JSON-LD (Коммит 16.1): из steps-блока. Визуальные шаги были
 * с Коммита 1, разметка — теперь: страницы конструктора получают
 * расширенный сниппет с 5 шагами сбора карточки. */
function howToJsonLd(page) {
  const steps = (page.blocks || []).find((b) => b.type === 'steps');
  if (!steps || !Array.isArray(steps.steps) || steps.steps.length === 0) return null;
  return {
    '@type': 'HowTo',
    name: page.h1,
    step: steps.steps.map((s, i) => ({
      '@type': 'HowToStep',
      position: i + 1,
      name: s.title,
      text: s.text,
    })),
  };
}

/* BreadcrumbList JSON-LD (Коммит 16.1): из опционального массива
 * page.breadcrumb = [{name, href}, …] — промежуточные крошки; первая
 * (главная) и последняя (текущая страница) добавляются автоматически. */
function breadcrumbJsonLd(page, siteUrl) {
  if (!Array.isArray(page.breadcrumb) || page.breadcrumb.length === 0) return null;
  const items = [
    { '@type': 'ListItem', position: 1, name: 'Главная', item: `${siteUrl}/` },
    ...page.breadcrumb.map((c, i) => ({
      '@type': 'ListItem',
      position: i + 2,
      name: c.name,
      item: `${siteUrl}${c.href}`,
    })),
    {
      '@type': 'ListItem',
      position: page.breadcrumb.length + 2,
      name: page.h1,
      item: `${siteUrl}${page.canonical || '/'}`,
    },
  ];
  return { '@type': 'BreadcrumbList', itemListElement: items };
}

/* Полный HTML-документ страницы.
 * ctx = { siteUrl, buildDate, attrs } (готовит build.mjs; attrs — снапшоты
 * обязательных полей площадок из content/seo/attrs/<platform>.json). */
export function renderPage(page, ctx) {
  const url = page.canonical ? `${ctx.siteUrl}${page.canonical}` : `${ctx.siteUrl}/`;
  const noindex = (page.robots || '').includes('noindex');
  const graph = [
    { '@type': 'WebSite', name: SITE_NAME, url: ctx.siteUrl },
    { '@type': 'Organization', name: SITE_NAME, url: ctx.siteUrl },
  ];
  const faq = faqJsonLd(page);
  if (faq) graph.push(faq);
  /* Коммит 16.1: HowTo (steps-блок) и BreadcrumbList (page.breadcrumb) */
  const howto = howToJsonLd(page);
  if (howto) graph.push(howto);
  const crumbs = breadcrumbJsonLd(page, ctx.siteUrl);
  if (crumbs) graph.push(crumbs);
  /* Фикс ревью (hardening): JSON.stringify не экранирует "</script>" —
   * последовательность в тексте FAQ/HowTo закрыла бы тег и открыла
   * возможность инъекции при будущих правках pages.json. JSON допускает
   * \u003c как эквивалент "<", парсеры schema.org это понимают. */
  const jsonLd = JSON.stringify({ '@context': 'https://schema.org', '@graph': graph }, null, 2)
    .replace(/</g, '\\u003c');
  /* Коммит 16.1: внешний обработчик pack-формы подключаем только на
   * страницах с блоком pack_form (сейчас /pricing) — остальным он не нужен */
  const hasPackForm = (page.blocks || []).some((b) => b.type === 'pack_form');

  return `<!DOCTYPE html>
<html lang="ru">
  <head>
    <meta charset="UTF-8">
    <script src="/legacy-redirect.js"></script>
${hasPackForm ? '    <script src="/seo-waitlist.js" defer></script>\n' : ''}    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>${esc(page.title)}</title>
    <meta name="description" content="${esc(page.description)}">
${page.canonical ? `    <link rel="canonical" href="${url}">` : ''}
${noindex ? `    <meta name="robots" content="${esc(page.robots)}">` : ''}
    <link rel="icon" type="image/svg+xml" href="/favicon.svg">
    <meta property="og:title" content="${esc(page.title)}">
    <meta property="og:description" content="${esc(page.description)}">
    <meta property="og:type" content="website">
    <meta property="og:url" content="${url}">
    <meta property="og:locale" content="ru_RU">
    <script type="application/ld+json">
${jsonLd}
    </script>
    <style>${CSS}
    </style>
  </head>
  <body>
    <header class="site-header">
      <a class="brand" href="/">${esc(SITE_NAME)}</a>
      <a class="header-cta" href="/app/demo">Попробовать демо</a>
    </header>
    <main>
${page.blocks.map((b) => renderBlock(b, page, ctx)).join('\n')}
    </main>
${renderFooter()}
  </body>
</html>
`;
}
