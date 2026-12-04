/* Дрифт-тест карты legacy-редиректов (ревью Коммита 2, I3/3.4).
 *
 * «Карта pub-страниц живёт в двух местах» — устранено: единственный
 * источник — tools/seo/redirect-map.json, всё остальное (public/
 * legacy-redirect.js, подключение в index.html и на страницах dist-seo,
 * CSP в security-headers.inc) — артефакты/следствия. Тест фиксирует
 * инварианты, чтобы дрифт (правка карты или артефакта руками, без
 * перегенерации `node tools/seo/build.mjs`) не прошёл молча ни локально
 * (npm test), ни в CI (дубль — git diff --exit-code после перегенерации).
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

import { renderRedirectArtifact } from './redirect-script.mjs';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools/seo
const FRONTEND = dirname(dirname(HERE)); // frontend/
const REPO = dirname(FRONTEND);

const map = JSON.parse(readFileSync(join(HERE, 'redirect-map.json'), 'utf8'));
const artifact = readFileSync(join(FRONTEND, 'public', 'legacy-redirect.js'), 'utf8');
const indexHtml = readFileSync(join(FRONTEND, 'index.html'), 'utf8');
const cspInc = readFileSync(join(REPO, 'deploy', 'nginx', 'conf.d', 'security-headers.inc'), 'utf8');

describe('дрифт-гейт карты legacy-редиректов (I3)', () => {
  it('артефакт public/legacy-redirect.js байт-в-байт равен генерации из карты', () => {
    // Изменение карты без `node tools/seo/build.mjs` — вот этот дрифт.
    // Ручная правка артефакта — тот же дрифт, в обратную сторону.
    expect(artifact).toBe(renderRedirectArtifact(map));
  });

  it('index.html подключает внешний /legacy-redirect.js и не содержит инлайн-копии', () => {
    expect(indexHtml).toContain('<script src="/legacy-redirect.js"></script>');
    // Инлайн-копия — регресс к «двум местам правды» (старая модель
    // Round 38: скрипт в index.html сверялся хэшем в CSP)
    expect(indexHtml).not.toContain('location.replace');
  });

  it('страницы dist-seo (layout.mjs) подключают тот же внешний артефакт', () => {
    const layout = readFileSync(join(HERE, 'layout.mjs'), 'utf8');
    expect(layout).toContain('<script src="/legacy-redirect.js"></script>');
  });

  it('CSP: script-src self, без sha256-хэшей (инлайн-скриптов больше нет)', () => {
    expect(cspInc).toContain("script-src 'self'");
    expect(cspInc).not.toContain("'sha256-");
  });

  it('карта валидна (Коммит 6 — per-page базы): public — объект без дублей, базы с ведущим /', () => {
    expect(map.public).toBeTypeOf('object');
    expect(Array.isArray(map.public)).toBe(false);
    expect(Object.keys(map.public).length).toBeGreaterThan(0);
    for (const [page, base] of Object.entries(map.public)) {
      expect(page).toMatch(/^[\w-]+$/);
      expect(base).toMatch(/^\/[\w-]*\/?$/);
    }
    expect(map.app_base).toMatch(/^\/[\w-]*\/?$/);
  });

  it('legal/help ведут на статические страницы корня, email-страницы остаются в SPA', () => {
    // Коммит 6: privacy/terms/help — статика dist-seo (try_files $uri.html),
    // verify-email/forgot-password/reset-password — гостевые SPA-роуты /app/…
    for (const page of ['privacy', 'terms', 'help']) {
      expect(map.public[page]).toBe('/');
    }
    for (const page of ['verify-email', 'forgot-password', 'reset-password']) {
      expect(map.public[page]).toBe('/app/');
    }
  });
});
