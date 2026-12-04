#!/usr/bin/env node
/* Генератор статического маркетинг-корня (Round 38, коммит 1 «SEO-инфра»).
 *
 * Выход dist-seo/: index.html, 404.html, robots.txt, sitemap.xml, favicon.svg.
 * Домен — env SITE_URL (дефолт https://migplace.ru); lastmod — дата сборки.
 *
 * Гейты (падают сборкой, дублируются в CI):
 *   1. pages.json: title ≤ 60, description ≤ 160, обязательные поля,
 *      уникальные slug, ровно одна главная (slug "");
 *   2. frontend/index.html содержит байт-в-байт canonical-скрипт
 *      redirect-map.json (legacy-редирект хэш-ссылок);
 *   3. deploy/nginx/conf.d/security-headers.inc содержит sha256(canonical)
 *      в CSP script-src (инлайн-скрипт разрешён точечно, не unsafe-inline).
 *      Файл лежит вне docker-контекста frontend — внутри образа проверка
 *      пропускается с пометкой, полный гейт живёт в CI.
 *
 * Sitemap строится из всех записей с robots без noindex (коммит 5 добавит
 * страницы — генератор уже читает массив).
 */
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { renderPage } from './layout.mjs';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools/seo
const FRONTEND = dirname(dirname(HERE)); // frontend/
const OUT = join(FRONTEND, 'dist-seo');
const SITE_URL = (process.env.SITE_URL || 'https://migplace.ru').replace(/\/+$/, '');
const BUILD_DATE = new Date().toISOString().slice(0, 10);

const fail = (msg) => {
  console.error(`SEO build: ${msg}`);
  process.exit(1);
};

/* ---------- canonical legacy-redirect-скрипт (redirect-map.json) ---------- */

const sq = (v) => `'${v}'`; // значения карты управляемые — кавычек внутри нет

function renderRedirectScript(m) {
  return [
    '(function () {',
    '  var h = location.hash;',
    "  if (h.indexOf('#/') !== 0) return;",
    "  var rest = h.slice(2), q = rest.indexOf('?');",
    '  var path = q < 0 ? rest : rest.slice(0, q);',
    "  var query = q < 0 ? '' : rest.slice(q);",
    `  var pub = [${m.public.map(sq).join(',')}];`,
    `  var base = pub.indexOf(path) >= 0 ? ${sq(m.public_base)} : ${sq(m.app_base)};`,
    '  location.replace(base + path + query);',
    '})();',
  ].join('\n');
}

const redirectMap = JSON.parse(readFileSync(join(HERE, 'redirect-map.json'), 'utf8'));
const REDIRECT_SCRIPT = renderRedirectScript(redirectMap);
const REDIRECT_HTML = `<script>${REDIRECT_SCRIPT}</script>`;
const REDIRECT_SHA256 = `'sha256-${createHash('sha256').update(REDIRECT_SCRIPT, 'utf8').digest('base64')}'`;

/* ---------- Гейт 1: pages.json ---------- */

const pages = JSON.parse(readFileSync(join(HERE, 'pages.json'), 'utf8'));
const slugs = new Set();
let homeCount = 0;

for (const p of pages) {
  const where = `pages.json[${p.slug === '' ? 'главная' : p.slug}]`;
  if (typeof p.title !== 'string' || !p.title) fail(`${where}: пустой title`);
  if (p.title.length > 60) fail(`${where}: title ${p.title.length} > 60 символов`);
  if (typeof p.description !== 'string' || !p.description) fail(`${where}: пустой description`);
  if (p.description.length > 160)
    fail(`${where}: description ${p.description.length} > 160 символов`);
  if (!p.h1) fail(`${where}: пустой h1`);
  if (!p.robots) fail(`${where}: пустой robots`);
  if (p.canonical !== null && !String(p.canonical).startsWith('/'))
    fail(`${where}: canonical должен быть путём «/…» или null`);
  if (!Array.isArray(p.blocks) || p.blocks.length === 0) fail(`${where}: нет блоков`);
  if (slugs.has(p.slug)) fail(`${where}: дубль slug`);
  slugs.add(p.slug);
  if (p.slug === '') homeCount += 1;
}
if (homeCount !== 1) fail(`pages.json: главная запись (slug "") должна быть одна, найдено ${homeCount}`);

/* ---------- Гейт 2: index.html ↔ redirect-map.json ---------- */

const indexHtml = readFileSync(join(FRONTEND, 'index.html'), 'utf8');
if (!indexHtml.includes(REDIRECT_SCRIPT)) {
  fail(
    'redirect-скрипт в frontend/index.html не совпадает с redirect-map.json ' +
      '(байт-в-байт). Скопируйте canonical из карты и синхронизируйте ' +
      'sha256 в deploy/nginx/conf.d/security-headers.inc.',
  );
}

/* ---------- Гейт 3: CSP-хэш в security-headers.inc ---------- */

const incPath = join(FRONTEND, '..', 'deploy', 'nginx', 'conf.d', 'security-headers.inc');
if (existsSync(incPath)) {
  const inc = readFileSync(incPath, 'utf8');
  if (!inc.includes(REDIRECT_SHA256)) {
    fail(
      `CSP не содержит хэш текущего redirect-скрипта. Обновите script-src в ` +
        `deploy/nginx/conf.d/security-headers.inc: ${REDIRECT_SHA256}`,
    );
  }
} else {
  console.log('  security-headers.inc вне build-контекста (docker) — сверка CSP-хэша пропущена, полный гейт в CI');
}

/* ---------- Генерация dist-seo/ ---------- */

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

const written = [];
const ctx = { siteUrl: SITE_URL, buildDate: BUILD_DATE, redirectScriptHtml: REDIRECT_HTML };

for (const p of pages) {
  const file = p.slug === '' ? 'index.html' : `${p.slug}.html`;
  writeFileSync(join(OUT, file), renderPage(p, ctx));
  written.push(file);
}

writeFileSync(
  join(OUT, 'robots.txt'),
  `User-agent: *
Disallow: /app/
Disallow: /api/
Disallow: /media/

Sitemap: ${SITE_URL}/sitemap.xml
`,
);
written.push('robots.txt');

const indexable = pages.filter((p) => !p.robots.includes('noindex'));
writeFileSync(
  join(OUT, 'sitemap.xml'),
  `<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
${indexable
  .map(
    (p) => `  <url>
    <loc>${SITE_URL}/${p.slug}</loc>
    <lastmod>${BUILD_DATE}</lastmod>
  </url>`,
  )
  .join('\n')}
</urlset>
`,
);
written.push('sitemap.xml');

cpSync(join(FRONTEND, 'public', 'favicon.svg'), join(OUT, 'favicon.svg'));
written.push('favicon.svg');

console.log(`SEO build: ${SITE_URL} → dist-seo/ (${written.join(', ')})`);
console.log(`  индексируемых страниц: ${indexable.length} из ${pages.length}; redirect sha256: ${REDIRECT_SHA256}`);
