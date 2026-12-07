/* Дрифт-гейт SEO-страниц конструктора (Коммит 16.1).
 *
 * Страницы /konstruktor-kartochki{,-ozon,-wildberries,-yandex-market,-uzum}
 * живут в pages.json и рендерятся билдом. Тест фиксирует инварианты ТЗ 16.1:
 *   - все 5 slug-ов в pages.json, площадочные предвыбирают конструктор
 *     (?target={platform}&utm_campaign=konstruktor-{platform});
 *   - билд (запускается тестом) кладёт в dist-seo все 5 файлов с H1,
 *     JSON-LD HowTo/FAQPage/BreadcrumbList и экранированными интерполяциями;
 *   - sitemap содержит 5 новых URL;
 *   - /pricing: форма pack_waitlist + внешний /seo-waitlist.js (CSP 'self');
 *   - артефакт public/seo-waitlist.js = генерация из waitlist-script.mjs;
 *   - Дельта 11.3 (M2): чекбокс согласия + ссылка на /privacy на форме,
 *     артефакт шлёт подписку ТОЛЬКО на консент-эндпоинт /api/public/waitlist
 *     (без beacon /api/public/event и без email в аналитике).
 */
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { renderWaitlistArtifact } from './waitlist-script.mjs';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools/seo
const FRONTEND = dirname(dirname(HERE)); // frontend/
const DIST = join(FRONTEND, 'dist-seo');
const WAITLIST_ARTIFACT = join(FRONTEND, 'public', 'seo-waitlist.js');

const INDEX_SLUG = 'konstruktor-kartochki';
const PLATFORM_SLUGS = {
  'konstruktor-kartochki-ozon': 'ozon',
  'konstruktor-kartochki-wildberries': 'wildberries',
  'konstruktor-kartochki-yandex-market': 'yandex',
  'konstruktor-kartochki-uzum': 'uzum',
};
const ALL_SLUGS = [INDEX_SLUG, ...Object.keys(PLATFORM_SLUGS)];

const pages = JSON.parse(readFileSync(join(HERE, 'pages.json'), 'utf8'));
const pageBySlug = Object.fromEntries(pages.map((p) => [p.slug, p]));

/* Один прогон билда на модуль: гейты pages.json + рендер dist-seo.
 * dist-seo — gitignored артефакт, перезапись безвредна. */
execFileSync(process.execPath, [join(HERE, 'build.mjs')], {
  cwd: FRONTEND,
  stdio: 'pipe',
});

describe('Коммит 16.1: SEO-страницы конструктора', () => {
  it('pages.json содержит индексную и 4 площадочные страницы', () => {
    for (const slug of ALL_SLUGS) {
      expect(pageBySlug[slug], `нет страницы ${slug}`).toBeTruthy();
      expect(pageBySlug[slug].robots).not.toContain('noindex');
    }
  });

  it('площадочные CTA ведут в конструктор с предвыбором площадки и utm', () => {
    for (const [slug, platform] of Object.entries(PLATFORM_SLUGS)) {
      const cta = pageBySlug[slug].blocks.find((b) => b.type === 'cta');
      expect(cta, `${slug}: нет cta-блока`).toBeTruthy();
      expect(cta.action.href).toBe(
        `/app/constructor?target=${platform}&utm_source=seo&utm_campaign=konstruktor-${platform}`,
      );
      expect(cta.secondary?.href).toBe('/app/demo');
    }
    // индексная — без target (площадку выберет пользователь)
    const idxCta = pageBySlug[INDEX_SLUG].blocks.find((b) => b.type === 'cta');
    expect(idxCta.action.href).toBe('/app/constructor?utm_source=seo&utm_campaign=konstruktor');
  });

  it('каждая площадочная страница ссылается на существующие perenos/oshibki', () => {
    for (const page of pages) {
      if (!page.slug.startsWith('konstruktor-kartochki-')) continue;
      for (const block of page.blocks) {
        for (const link of block.items || []) {
          if (!link.href?.startsWith('/')) continue;
          const target = pageBySlug[link.href.slice(1)];
          expect(target, `${page.slug}: битая перелинковка ${link.href}`).toBeTruthy();
        }
      }
    }
  });

  it('dist-seo: все 5 файлов, в каждом H1 и JSON-LD HowTo + FAQPage', () => {
    for (const slug of ALL_SLUGS) {
      const html = readFileSync(join(DIST, `${slug}.html`), 'utf8');
      expect(html).toContain(`<h1>${pageBySlug[slug].h1}</h1>`);
      const graph = JSON.parse(
        html.match(/<script type="application\/ld\+json">\n([\s\S]*?)\n\s*<\/script>/)[1],
      )['@graph'];
      const types = graph.map((g) => g['@type']);
      expect(types).toContain('HowTo');
      expect(types).toContain('FAQPage');
      if (slug !== INDEX_SLUG) {
        expect(types).toContain('BreadcrumbList');
      }
      // экранирование интерполяций: сырых плейсхолдеров и инлайн-JS нет
      // (JSON-LD — данные, не исполняемый скрипт; CSP script-src 'self')
      expect(html).not.toContain('${');
      expect(html).not.toMatch(
        /<script(?![^>]*(src=|type="application\/ld\+json"))[^>]*>[^<]*\w/,
      );
    }
  });

  it('sitemap.xml содержит все 5 URL', () => {
    const sitemap = readFileSync(join(DIST, 'sitemap.xml'), 'utf8');
    for (const slug of ALL_SLUGS) {
      expect(sitemap).toContain(`/${slug}`);
    }
  });

  it('pricing: pack-форма + внешний скрипт; артефакт = генерация', () => {
    const html = readFileSync(join(DIST, 'pricing.html'), 'utf8');
    expect(html).toContain('data-pack-waitlist');
    expect(html).toContain('<script src="/seo-waitlist.js" defer></script>');
    expect(readFileSync(WAITLIST_ARTIFACT, 'utf8')).toBe(renderWaitlistArtifact());
    // Фикс ревью: артефакт обязан лежать и в корне dist-seo — /pricing
    // ссылается на абсолютный /seo-waitlist.js, который отдаёт nginx из
    // корня раздачи. Без копии формы в проде молча деградирует до 405.
    expect(readFileSync(join(DIST, 'seo-waitlist.js'), 'utf8')).toBe(
      renderWaitlistArtifact(),
    );
  });

  it('pricing: честная копия — без цен паков и «10 SKU» (Дельта 11.2, M1)', () => {
    // Биллинга нет: живая копия не обещает плановые цены паков и «первые
    // 10 SKU бесплатно». Плановые цифры живут только в бэклоге/ТЗ 9.
    // Если гейт упал — сознательно внесите цены в ТЗ и обновите этот тест.
    const raw = readFileSync(join(HERE, 'pages.json'), 'utf8');
    for (const needle of ['990', '2 490', '6 990', '10 SKU']) {
      expect(raw.includes(needle), `pages.json содержит «${needle}»`).toBe(false);
    }
    const html = readFileSync(join(DIST, 'pricing.html'), 'utf8');
    expect(html).toContain('Что будет платным'); // секция без объёмов и цен
    expect(html).toContain('id="waitlist"'); // анкер /pricing#waitlist
  });

  it('pricing: consent-подписка без PII в аналитике (Дельта 11.3, M2)', () => {
    const html = readFileSync(join(DIST, 'pricing.html'), 'utf8');
    // чекбокс согласия (обязателен: сервер без него — 400 CONSENT_REQUIRED)
    // + ссылка на публичную политику 152-ФЗ
    expect(html).toContain('name="consent"');
    expect(html).toMatch(/pack-consent[\s\S]*?href="\/privacy"/);
    // артефакт = генерация (перегенерирован вместе с источником)
    const artifact = readFileSync(WAITLIST_ARTIFACT, 'utf8');
    expect(artifact).toBe(renderWaitlistArtifact());
    // подписка — ТОЛЬКО на выделенный консент-эндпоинт; beacon аналитики
    // больше не используется (email не попадает в product_events.props)
    expect(artifact).toContain("'/api/public/waitlist'");
    expect(artifact).not.toContain('/api/public/event');
    expect(artifact).toContain('consent: true');
    // копия в dist-seo — та же (раздаёт nginx из корня)
    expect(readFileSync(join(DIST, 'seo-waitlist.js'), 'utf8')).toBe(artifact);
  });
});
