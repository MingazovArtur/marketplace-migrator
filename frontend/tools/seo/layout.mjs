/* Шаблон статических SEO-страниц (Round 38, коммит 1 «SEO-инфра»).
 *
 * Без React и без id="root": индексируемый маркетинг-корень сайта.
 * Вызывается только из build.mjs; в коммите 5 сюда же лягут 18 страниц
 * контент-матрицы — шаблон уже читает массив записей pages.json.
 *
 * Redirect-скрипт (ревью Коммита 2, I3): подключается ВНЕШНИМ тегом
 * <script src="/legacy-redirect.js"> — это артефакт генерации из
 * redirect-map.json (tools/seo/redirect-script.mjs), лежит в корне
 * dist-seo/ и раздаётся с корня сайта. Тег — первый в <head>:
 * редирект обязан сработать до любых других ресурсов.
 */

export const SITE_NAME = 'Marketplace Migrator';

/* Футер — общий каркас всех страниц (контакты: в текущем лендинге Round 38
 * контактов нет — «из текущего лендинга» взять нечего; слот заполняется
 * здесь одной правкой при появлении, пустые значения не рендерятся). */
export const FOOTER = {
  links: [
    { href: '/app/help', label: 'Справка' },
    { href: '/app/privacy', label: 'Политика конфиденциальности' },
    { href: '/app/terms', label: 'Пользовательское соглашение' },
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
`;

const esc = (s) =>
  String(s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

function renderBlock(block, page) {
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
        <a class="cta-btn" href="${esc(block.action.href)}">${esc(block.action.label)}</a>
      </section>`;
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

/* Полный HTML-документ страницы.
 * ctx = { siteUrl, buildDate } (готовит build.mjs). */
export function renderPage(page, ctx) {
  const url = page.canonical ? `${ctx.siteUrl}${page.canonical}` : `${ctx.siteUrl}/`;
  const noindex = (page.robots || '').includes('noindex');
  const jsonLd = JSON.stringify(
    {
      '@context': 'https://schema.org',
      '@graph': [
        { '@type': 'WebSite', name: SITE_NAME, url: ctx.siteUrl },
        { '@type': 'Organization', name: SITE_NAME, url: ctx.siteUrl },
      ],
    },
    null,
    2,
  );

  return `<!DOCTYPE html>
<html lang="ru">
  <head>
    <meta charset="UTF-8">
    <script src="/legacy-redirect.js"></script>
    <meta name="viewport" content="width=device-width, initial-scale=1">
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
      <a class="header-cta" href="/app/">Открыть приложение</a>
    </header>
    <main>
${page.blocks.map((b) => renderBlock(b, page)).join('\n')}
    </main>
${renderFooter()}
  </body>
</html>
`;
}
