/* Дрифт-гейт SEO-страниц конструктора (Коммит 16.1, R60/16.2).
 *
 * Страницы /konstruktor-kartochki{,-ozon,-wildberries,-yandex-market,-uzum}
 * живут в pages.json и рендерятся билдом. Тест фиксирует инварианты ТЗ 16.1:
 *   - все slug-и поддержанных площадок в pages.json, площадочные предвыбирают
 *     конструктор (?target={platform}&utm_campaign=konstruktor-{platform});
 *   - билд (запускается тестом) кладёт в dist-seo все файлы с H1,
 *     JSON-LD HowTo/FAQPage/BreadcrumbList и экранированными интерполяциями;
 *   - sitemap содержит все новые URL;
 *   - /pricing: форма pack_waitlist + внешний /seo-waitlist.js (CSP 'self');
 *   - артефакт public/seo-waitlist.js = генерация из waitlist-script.mjs;
 *   - Дельта 11.3 (M2): чекбокс согласия + ссылка на /privacy на форме,
 *     артефакт шлёт подписку ТОЛЬКО на консент-эндпоинт /api/public/waitlist
 *     (без beacon /api/public/event и без email в аналитике).
 *
 * 16.2 (R60, сознательное отклонение от «9 страниц»): матрица ПРИВЯЗАНА к
 * CONSTRUCTOR_PLATFORMS (backend/services/constructor.py) — единственному
 * источнику правды о том, какие площадки конструктор реально поддерживает.
 * Сегодня это ozon/wildberries/yandex/uzum (у них есть категории со спеками:
 * ozon/wb/yandex — platform_category_specs, uzum — дерево эталона); для
 * magnit/megamarket/aliexpress/holodilnik конструктор НЕ работает: селектор
 * категорий пуст, а CTA ?target={platform} молча подставил бы первую
 * доступную — посадочная обещала бы то, чего продукт не делает. Расширение
 * матрицы = продуктовая задача (спеки категорий + формы + валидация), не
 * SEO-копия; когда CONSTRUCTOR_PLATFORMS вырастет, этот гейт ПОТРЕБУЕТ
 * новые страницы автоматически (и запрещает страницы без поддержки).
 * Обоснование — docs/engineering.md §26.6.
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
/* Платформа → slug площадочной страницы (16.2: маппинг полный на все
 * 8 площадок реестра Platform — гейт сам выберет поддержанные). */
const PLATFORM_SLUG_SUFFIX = {
  ozon: 'konstruktor-kartochki-ozon',
  wildberries: 'konstruktor-kartochki-wildberries',
  yandex: 'konstruktor-kartochki-yandex-market',
  uzum: 'konstruktor-kartochki-uzum',
  magnit: 'konstruktor-kartochki-magnit-market',
  megamarket: 'konstruktor-kartochki-megamarket',
  aliexpress: 'konstruktor-kartochki-aliexpress',
  holodilnik: 'konstruktor-kartochki-holodilnik',
};

/* Единственный источник правды о площадках конструктора — бэкенд-константа.
 * Парсим её из исходника (без импорта python): гейт падает, если константу
 * переименовали/перенесли — это тоже дрифт. */
const constructorSrc = readFileSync(
  join(FRONTEND, '..', 'backend', 'services', 'constructor.py'),
  'utf8',
);
const platformsMatch = constructorSrc.match(/CONSTRUCTOR_PLATFORMS\s*=\s*\(([^)]*)\)/);
if (!platformsMatch) {
  throw new Error(
    'SEO drift: CONSTRUCTOR_PLATFORMS не найден в backend/services/constructor.py — ' +
      'гейт 16.2 не может сверить матрицу с поддержкой конструктора',
  );
}
const SUPPORTED_PLATFORMS = [...platformsMatch[1].matchAll(/"([a-z]+)"/g)].map((x) => x[1]);
if (SUPPORTED_PLATFORMS.length === 0) {
  throw new Error('SEO drift: CONSTRUCTOR_PLATFORMS пуст — конструктор без площадок?');
}

const PLATFORM_SLUGS = Object.fromEntries(
  SUPPORTED_PLATFORMS.map((p) => {
    const slug = PLATFORM_SLUG_SUFFIX[p];
    if (!slug) throw new Error(`SEO drift: нет slug-маппинга для площадки ${p} (16.2)`);
    return [slug, p];
  }),
);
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
  it('pages.json содержит индексную и все площадки из CONSTRUCTOR_PLATFORMS', () => {
    for (const slug of ALL_SLUGS) {
      expect(pageBySlug[slug], `нет страницы ${slug}`).toBeTruthy();
      expect(pageBySlug[slug].robots).not.toContain('noindex');
    }
    expect(SUPPORTED_PLATFORMS.length).toBeGreaterThan(0);
  });

  it('16.2: матрица синхронна CONSTRUCTOR_PLATFORMS — ни страницы-без-поддержки, ни площадки-без-страницы', () => {
    /* Страница «Конструктор для X» без поддержки X — ложное обещание:
     * CTA ?target=X молча подставляет первую доступную площадку. */
    const allowed = new Set([INDEX_SLUG, ...SUPPORTED_PLATFORMS.map((p) => PLATFORM_SLUG_SUFFIX[p])]);
    for (const page of pages) {
      if (!page.slug.startsWith('konstruktor-kartochki')) continue;
      expect(
        allowed.has(page.slug),
        `${page.slug}: страница без поддержки конструктора ` +
          `(CONSTRUCTOR_PLATFORMS = ${SUPPORTED_PLATFORMS.join(', ')}; см. docs §26.6)`,
      ).toBe(true);
    }
    /* Обратное направление: расширили конструктор — добавьте страницу. */
    for (const p of SUPPORTED_PLATFORMS) {
      expect(
        pageBySlug[PLATFORM_SLUG_SUFFIX[p]],
        `${p} поддержан конструктором, но нет посадочной ${PLATFORM_SLUG_SUFFIX[p]}`,
      ).toBeTruthy();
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

  it('dist-seo: все файлы матрицы, в каждом H1 и JSON-LD HowTo + FAQPage', () => {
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

  it('sitemap.xml содержит все URL матрицы', () => {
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
