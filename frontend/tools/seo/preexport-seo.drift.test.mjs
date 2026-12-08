/* Дрифт-гейт SEO-страницы «Проверка перед выгрузкой» (Коммит 17).
 *
 * Страница /proverka-kartochki-pered-vygruzkoy живёт в pages.json и
 * рендерится билдом. Тест фиксирует инварианты ТЗ:
 *   - страница в pages.json, CTA ведёт в /app/demo;
 *   - перелинковка со ВСЕХ страниц ошибок oshibki-zagruzki-* на неё;
 *   - билд кладёт файл в dist-seo с H1, FAQ JSON-LD;
 *   - sitemap содержит новый URL;
 *   - честность: дисклеймер про справочность и снапшот источников
 *     (сервис не выдаёт себя за юриста, проверки не paywall).
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools/seo
const FRONTEND = dirname(dirname(HERE)); // frontend/
const DIST = join(FRONTEND, 'dist-seo');

const SLUG = 'proverka-kartochki-pered-vygruzkoy';
const ERROR_PAGES = [
  'oshibki-zagruzki-ozon',
  'oshibki-zagruzki-wildberries',
  'oshibki-zagruzki-yandex',
  'oshibki-zagruzki-magnit',
  'oshibki-zagruzki-uzum',
];

const pages = JSON.parse(readFileSync(join(HERE, 'pages.json'), 'utf8'));
const pageBySlug = Object.fromEntries(pages.map((p) => [p.slug, p]));

/* Один прогон билда на модуль: dist-seo — gitignored артефакт. */
execFileSync(process.execPath, [join(HERE, 'build.mjs')], {
  cwd: FRONTEND,
  stdio: 'pipe',
});

describe('Коммит 17: SEO-страница проверки перед выгрузкой', () => {
  it('страница есть в pages.json и индексируется', () => {
    const page = pageBySlug[SLUG];
    expect(page, `нет страницы ${SLUG}`).toBeTruthy();
    expect(page.robots).not.toContain('noindex');
    expect(page.canonical).toBe(`/${SLUG}`);
    expect(page.h1.toLowerCase()).toContain('проверка карточки');
  });

  it('CTA ведёт в бесплатное демо (проверки — не paywall)', () => {
    const cta = pageBySlug[SLUG].blocks.find((b) => b.type === 'cta');
    expect(cta, 'нет cta-блока').toBeTruthy();
    expect(cta.action.href.startsWith('/app/demo')).toBe(true);
    // Честность: страница прямо говорит, что проверки бесплатные
    expect(cta.text.toLowerCase()).toContain('бесплатн');
  });

  it('дисклеймер справочности обязателен (не юридическая консультация)', () => {
    const page = pageBySlug[SLUG];
    const all = JSON.stringify(page);
    expect(all).toContain('не является юридической консультацией');
    expect(all).toContain('снапшот');
    expect(all).toContain('2425');
  });

  it('перелинковка со всех страниц ошибок загрузки', () => {
    for (const slug of ERROR_PAGES) {
      const links = pageBySlug[slug].blocks.find((b) => b.type === 'links');
      expect(links, `${slug}: нет links-блока`).toBeTruthy();
      const hit = (links.items || []).find((i) => i.href === `/${SLUG}`);
      expect(hit, `${slug}: нет ссылки на /${SLUG}`).toBeTruthy();
    }
    // Обратная перелинковка со страницы проверки — только на существующие
    const own = pageBySlug[SLUG].blocks.find((b) => b.type === 'links');
    for (const item of own.items) {
      expect(pageBySlug[item.href.slice(1)], `битая ссылка ${item.href}`).toBeTruthy();
    }
  });

  it('dist-seo: файл с H1 и FAQ JSON-LD', () => {
    const html = readFileSync(join(DIST, `${SLUG}.html`), 'utf8');
    expect(html).toContain(`<h1>${pageBySlug[SLUG].h1}</h1>`);
    expect(html).toContain('FAQPage');
    // Дисклеймер доезжает до готовой страницы
    expect(html).toContain('не является юридической консультацией');
  });

  it('sitemap содержит новый URL', () => {
    const sitemap = readFileSync(join(DIST, 'sitemap.xml'), 'utf8');
    expect(sitemap).toContain(`/${SLUG}`);
  });
});
