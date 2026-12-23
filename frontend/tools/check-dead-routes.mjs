#!/usr/bin/env node
/* Гейт ТЗ 14.2/14.3/14.4: литералы удалённых маршрутов допустимы только в
 * редирект-маппингах App.jsx (Route path → Navigate + LEGACY_VIEW_REDIRECTS).
 *
 * Правила добавляются по мере удаления маршрутов (каждый коммит остаётся
 * зелёным): uzum-api — ТЗ 14.2; dashboard — ТЗ 14.3; import — ТЗ 14.4.
 *
 * Запуск: node tools/check-dead-routes.mjs (CI, до npm ci — падает быстро). */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(root, 'src');
const APP_REL = 'src/App.jsx';

/* Маршруты, отдельные страницы/пункты меню которых удалены. Редирект обязан
 * жить в App.jsx — everywhere else литерал '/<route>' запрещён. */
const RULES = [
  { route: 'uzum-api', tz: 'ТЗ 14.2', redirect: '/products?target=uzum' },
  { route: 'dashboard', tz: 'ТЗ 14.3', redirect: '/analytics?tab=overview' },
  { route: 'import', tz: 'ТЗ 14.4', redirect: '/products?import=1' },
];

const collect = (dir, acc) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) collect(p, acc);
    else if (/\.(jsx|js)$/.test(name) && !/\.test\.(jsx|js)$/.test(name)) acc.push(p);
  }
};

const files = [];
collect(SRC, files);

const rel = (p) => p.slice(root.length + 1).replace(/\\/g, '/');

let failures = 0;
const appText = readFileSync(join(root, APP_REL), 'utf8');

for (const { route, tz, redirect } of RULES) {
  const literal = new RegExp(`["'\`]/${route}["'\`]`);
  for (const f of files) {
    const r = rel(f);
    if (r === APP_REL) continue;
    const text = readFileSync(f, 'utf8');
    if (literal.test(text)) {
      failures += 1;
      console.error(
        `ОШИБКА [dead-routes]: ${r} содержит литерал '/${route}' ` +
          `(${tz}). Вне App.jsx маршрут не должен встречаться — переведите ссылку на ${redirect}.`,
      );
    }
  }
  // Сверяем, что редирект действительно существует (App.jsx)
  const hasRoute = appText.includes(`path="/${route}"`);
  const hasRedirect = appText.includes(`to="${redirect}"`);
  if (!hasRoute || !hasRedirect) {
    failures += 1;
    console.error(
      `ОШИБКА [dead-routes]: App.jsx обязан содержать redirect route path="/${route}" → ` +
        `Navigate to="${redirect}" (${tz}).`,
    );
  }
}

if (failures) {
  console.error(`Гейт dead-routes: ${failures} нарушений.`);
  process.exit(1);
}

console.log('OK [dead-routes]: удалённые маршруты живут только в редирект-маппинге App.jsx.');
