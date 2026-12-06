#!/usr/bin/env node
/* Генератор статического маркетинг-корня (Round 38, коммит 1 «SEO-инфра»;
 * ревью Коммита 2 (I3/3.4) — артефактная модель redirect-скрипта).
 *
 * Выход dist-seo/: index.html, 404.html, robots.txt, sitemap.xml, favicon.svg,
 * legacy-redirect.js. Домен — env SITE_URL (дефолт https://migplace.ru);
 * lastmod — дата сборки.
 *
 * Коммит 6 (контент-матрица): таблицы обязательных атрибутов рендерятся
 * из снапшотов frontend/content/seo/attrs/<platform>.json (генерация —
 * backend/tools/dump_seo_attrs.py, снапшоты коммитятся). Билд читает их
 * БЕЗ сети и БД; отсутствующий снапшот у attr_table-блока — падение
 * сборки (факты, а не вода).
 *
 * Единственный источник карты legacy-редиректов — redirect-map.json.
 * Скрипт больше НЕ инлайнится в index.html (раньше копия жила в двух
 * местах и сверялась sha256 в CSP): build.mjs ГЕНЕРИРУЕТ артефакт
 * frontend/public/legacy-redirect.js, index.html и страницы dist-seo
 * подключают его тегом <script src="/legacy-redirect.js"> (разрешён CSP
 * через script-src 'self', без хэшей). Сборка идёт ДО vite build
 * (package.json: «node tools/seo/build.mjs && vite build»), чтобы vite
 * скопировал свежий артефакт из public/ в dist/.
 *
 * Гейты (падают сборкой, дублируются в CI):
 *   1. pages.json: title ≤ 60, description ≤ 160, обязательные поля,
 *      уникальные slug, ровно одна главная (slug "");
 *   2. frontend/index.html подключает /legacy-redirect.js внешним тегом
 *      и не содержит инлайн-копии redirect-скрипта (location.replace);
 *   3. deploy/nginx/conf.d/security-headers.inc: script-src 'self' без
 *      sha256-хэшей (инлайн-скриптов больше нет; хэш был бы мёртвой
 *      конфигурацией). Файл лежит вне docker-контекста frontend — внутри
 *      образа проверка пропускается с пометкой, полный гейт живёт в CI.
 *   4. Дрифт-гейт — в CI: после перегенерации git diff --exit-code по
 *      public/legacy-redirect.js (правка карты без перегенерации = падение);
 *      локально то же проверяет vitest-тест redirect-map.drift.test.mjs.
 *
 * Sitemap строится из всех записей с robots без noindex (коммит 5 добавит
 * страницы — генератор уже читает массив).
 */
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { renderRedirectArtifact } from './redirect-script.mjs';
import { renderWaitlistArtifact } from './waitlist-script.mjs';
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

/* ---------- canonical legacy-redirect (redirect-map.json — единственный источник) ---------- */

const redirectMap = JSON.parse(readFileSync(join(HERE, 'redirect-map.json'), 'utf8'));
const REDIRECT_ARTIFACT = renderRedirectArtifact(redirectMap);
const REDIRECT_TAG = '<script src="/legacy-redirect.js"></script>';
const REDIRECT_FILE = join(FRONTEND, 'public', 'legacy-redirect.js');

// Артефакт перегенерируется при каждой сборке — «закоммиченная копия» и
// «сгенерированная» не могут разъехаться молча: CI-шаг с git diff ловит
// дрифт, локально — vitest-тест redirect-map.drift.test.mjs.
writeFileSync(REDIRECT_FILE, REDIRECT_ARTIFACT);

/* Коммит 16.1: артефакт обработчика pack-формы (те же инварианты:
 * единственный источник — tools/seo/waitlist-script.mjs, дрифт ловит
 * CI-шаг git diff по public/ и vitest-тест konstruktor-seo.drift.test.mjs) */
const WAITLIST_ARTIFACT = renderWaitlistArtifact();
const WAITLIST_FILE = join(FRONTEND, 'public', 'seo-waitlist.js');
writeFileSync(WAITLIST_FILE, WAITLIST_ARTIFACT);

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
  // Коммит 6: FAQ — 3–5 вопросов (требование контент-матрицы)
  const faq = p.blocks.find((b) => b.type === 'faq');
  if (faq && (!Array.isArray(faq.items) || faq.items.length < 3 || faq.items.length > 5))
    fail(`${where}: faq должен содержать 3–5 вопросов (сейчас ${faq.items?.length ?? 0})`);
  if (slugs.has(p.slug)) fail(`${where}: дубль slug`);
  slugs.add(p.slug);
  if (p.slug === '') homeCount += 1;
}
if (homeCount !== 1) fail(`pages.json: главная запись (slug "") должна быть одна, найдено ${homeCount}`);

/* ---------- Гейт 2: index.html подключает артефакт, инлайн-копии нет ---------- */

const indexHtml = readFileSync(join(FRONTEND, 'index.html'), 'utf8');
if (!indexHtml.includes(REDIRECT_TAG) || indexHtml.includes('location.replace')) {
  fail(
    'frontend/index.html должен подключать redirect-скрипт внешним тегом ' +
      `<script src="/legacy-redirect.js"></script> (артефакт генерации build.mjs) ` +
      'и не содержать инлайн-копию (location.replace) — ревью Коммита 2, I3.',
  );
}

/* ---------- Гейт 3: CSP без sha256 (скрипт внешний, разрешён через 'self') ---------- */

const incPath = join(FRONTEND, '..', 'deploy', 'nginx', 'conf.d', 'security-headers.inc');
if (existsSync(incPath)) {
  const inc = readFileSync(incPath, 'utf8');
  if (!inc.includes("script-src 'self'") || inc.includes("'sha256-")) {
    fail(
      `CSP в deploy/nginx/conf.d/security-headers.inc должна содержать script-src 'self' ` +
        `без sha256-хэшей: redirect-скрипт теперь внешний (/legacy-redirect.js, артефакт ` +
        `генерации), инлайн-хэш был бы мёртвой конфигурацией.`,
    );
  }
} else {
  console.log('  security-headers.inc вне build-контекста (docker) — сверка CSP пропущена, полный гейт в CI');
}

/* ---------- Снапшоты обязательных атрибутов (Коммит 6) ---------- */

const ATTRS_DIR = join(FRONTEND, 'content', 'seo', 'attrs');
const attrs = {};
if (existsSync(ATTRS_DIR)) {
  for (const f of readdirSync(ATTRS_DIR)) {
    if (f.endsWith('.json')) {
      const platform = f.replace('.json', '');
      attrs[platform] = JSON.parse(readFileSync(join(ATTRS_DIR, f), 'utf8'));
    }
  }
}

/* ---------- Генерация dist-seo/ ---------- */

rmSync(OUT, { recursive: true, force: true });
mkdirSync(OUT, { recursive: true });

const written = [];
const ctx = { siteUrl: SITE_URL, buildDate: BUILD_DATE, attrs };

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

// Артефакт redirect-скрипта — и в корне dist-seo: страницы ссылаются на
// /legacy-redirect.js, nginx отдаёт его regex-location'ом для .js из корня
// раздачи (SPA из /app/ ссылается на тот же абсолютный путь).
cpSync(REDIRECT_FILE, join(OUT, 'legacy-redirect.js'));
written.push('legacy-redirect.js');

// Коммит 16.1 (фикс ревью): артефакт pack-формы — тоже в корень dist-seo:
// /pricing подключает его абсолютным путём /seo-waitlist.js, а без копии
// сюда nginx отдавал бы 404 и форма деградировала до нативного POST (405).
// Инвариант «в dist-seo лежит ровно тот же артефакт» гейтит
// konstruktor-seo.drift.test.mjs.
cpSync(WAITLIST_FILE, join(OUT, 'seo-waitlist.js'));
written.push('seo-waitlist.js');

console.log(`SEO build: ${SITE_URL} → dist-seo/ (${written.join(', ')})`);
console.log(
  `  индексируемых страниц: ${indexable.length} из ${pages.length}; артефакт legacy-redirect.js перегенерирован`,
);
