/* Дрифт-гейт SEO-страниц Kaspi (Коммит 11, файловая полоса).
 *
 * Страницы /perenos-ozon-kaspi, /perenos-wb-kaspi, /shablon-kaspi-prays,
 * /oshibki-kaspi-markirovka живут в pages.json и рендерятся билдом.
 * Тест фиксирует инварианты ТЗ коммита 11 (H3):
 *   - все 4 slug-а в pages.json, CTA ведёт в /app/kaspi с utm-метками;
 *   - перелинковка ссылается только на существующие страницы;
 *   - билд (запускается тестом) кладёт в dist-seo все 4 файла с H1,
 *     JSON-LD HowTo/FAQPage/BreadcrumbList и таблицей атрибутов Kaspi
 *     (attr_table разрешается снапшотом content/seo/attrs/kaspi.json);
 *   - sitemap содержит 4 новых URL;
 *   - честность: страницы не обещают API-создание карточек (Коммиты 12–13).
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools/seo
const FRONTEND = dirname(dirname(HERE)); // frontend/
const DIST = join(FRONTEND, 'dist-seo');
const ATTRS = join(FRONTEND, 'content', 'seo', 'attrs', 'kaspi.json');

const SLUGS = ['perenos-ozon-kaspi', 'perenos-wb-kaspi', 'shablon-kaspi-prays', 'oshibki-kaspi-markirovka'];

const pages = JSON.parse(readFileSync(join(HERE, 'pages.json'), 'utf8'));
const pageBySlug = Object.fromEntries(pages.map((p) => [p.slug, p]));

/* Один прогон билда на модуль: гейты pages.json + рендер dist-seo.
 * dist-seo — gitignored артефакт, перезапись безвредна. */
execFileSync(process.execPath, [join(HERE, 'build.mjs')], {
  cwd: FRONTEND,
  stdio: 'pipe',
});

describe('Коммит 11: SEO-страницы Kaspi', () => {
  it('pages.json содержит все 4 страницы с честным контентом', () => {
    for (const slug of SLUGS) {
      expect(pageBySlug[slug], `нет страницы ${slug}`).toBeTruthy();
      expect(pageBySlug[slug].robots).not.toContain('noindex');
      // attr_table Kaspi обязателен (снапшот из гида, «не выдумывать»)
      const attrBlock = pageBySlug[slug].blocks.find((b) => b.type === 'attr_table');
      expect(attrBlock, `${slug}: нет attr_table`).toBeTruthy();
      expect(attrBlock.platform).toBe('kaspi');
    }
  });

  it('CTA ведёт в файловую полосу /app/kaspi с utm-метками', () => {
    for (const slug of SLUGS) {
      const cta = pageBySlug[slug].blocks.find((b) => b.type === 'cta');
      expect(cta, `${slug}: нет cta-блока`).toBeTruthy();
      expect(cta.action.href.startsWith('/app/kaspi?utm_source=seo&utm_campaign=kaspi-')).toBe(true);
      // secondary — демо или контекстная внутренняя страница (существует)
      const secondary = cta.secondary?.href;
      expect(secondary, `${slug}: нет secondary-CTA`).toBeTruthy();
      if (secondary !== '/app/demo') {
        expect(pageBySlug[secondary.slice(1)], `${slug}: битый secondary ${secondary}`).toBeTruthy();
      }
    }
  });

  it('перелинковка ссылается только на существующие страницы', () => {
    for (const page of pages) {
      if (!page.slug.endsWith('-kaspi') && !page.slug.includes('kaspi-')) continue;
      for (const block of page.blocks) {
        for (const link of block.items || []) {
          if (!link.href?.startsWith('/') || link.href.startsWith('/app/')) continue;
          const target = pageBySlug[link.href.slice(1)];
          expect(target, `${page.slug}: битая перелинковка ${link.href}`).toBeTruthy();
        }
      }
    }
  });

  it('dist-seo: 4 файла с H1, JSON-LD и таблицей колонок прайс-листа', () => {
    for (const slug of SLUGS) {
      const html = readFileSync(join(DIST, `${slug}.html`), 'utf8');
      expect(html).toContain(`<h1>${pageBySlug[slug].h1}</h1>`);

      const graph = JSON.parse(
        html.match(/<script type="application\/ld\+json">\n([\s\S]*?)\n\s*<\/script>/)[1],
      )['@graph'];
      const types = graph.map((g) => g['@type']);
      expect(types).toContain('HowTo');
      expect(types).toContain('FAQPage');
      expect(types).toContain('BreadcrumbList');

      // таблица обязательных полей рендерится из снапшота гида
      expect(html).toContain('PP1–PP5');
      expect(html).not.toContain('${'); // интерполяции экранированы
    }
  });

  it('sitemap.xml содержит все 4 URL', () => {
    const sitemap = readFileSync(join(DIST, 'sitemap.xml'), 'utf8');
    for (const slug of SLUGS) {
      expect(sitemap).toContain(`/${slug}`);
    }
  });

  it('снапшот attrs/kaspi.json — из гида, с честной пометкой о кабинетных справочниках', () => {
    const attrs = JSON.parse(readFileSync(ATTRS, 'utf8'));
    expect(attrs.platform).toBe('kaspi');
    expect(attrs.source).toContain('docs/kaspi-api.md');
    expect(attrs.note).toContain('кабинете');
    const names = attrs.base_required.map((r) => r.name);
    expect(names).toEqual(['SKU', 'model', 'brand', 'price', 'PP1–PP5', 'preorder']);
  });

  it('честность: страницы не обещают API-создание карточек', () => {
    for (const slug of SLUGS) {
      const html = readFileSync(join(DIST, `${slug}.html`), 'utf8');
      // создание карточек — кабинет/ZIP; API-контур — Коммиты 12–13
      expect(html).toContain('кабинете');
    }
  });
});
