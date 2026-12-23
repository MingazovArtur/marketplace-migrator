#!/usr/bin/env node
/* Гейт ТЗ 14.4: тестовые ключи не попадают в прод-бандл.
 *
 * «Тест-ключ: testtest» и «mock_wb_key» — dev-подсказки: в проде они
 * подменяются (utils/importHints.js, import.meta.env.DEV + DCE сборки).
 * Гейт запускается ПОСЛЕ `npm run build` и сканирует dist/ — если тестовое
 * значение просочилось в собранные assets, CI падает.
 *
 * Запуск: node tools/check-no-testkey-in-bundle.mjs (после vite build). */
import { readdirSync, readFileSync, statSync, existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const dist = join(root, 'dist');

if (!existsSync(dist)) {
  console.error('ОШИБКА [no-testkey]: dist/ не найден — запустите `npm run build` до гейта.');
  process.exit(1);
}

const FORBIDDEN = [/test:test/i, /mock_wb_key/i];

const collect = (dir, acc) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) collect(p, acc);
    else acc.push(p);
  }
};

const files = [];
collect(dist, files);

let failures = 0;
for (const f of files) {
  const text = readFileSync(f, 'utf8');
  for (const re of FORBIDDEN) {
    if (re.test(text)) {
      failures += 1;
      console.error(
        `ОШИБКА [no-testkey]: ${f} содержит тестовое значение ${re} — ` +
          'прод-бандл не должен знать dev-ключей (см. utils/importHints.js, ТЗ 14.4).',
      );
    }
  }
}

if (failures) {
  console.error(`Гейт no-testkey: ${failures} нарушений (ТЗ 14.4).`);
  process.exit(1);
}

console.log('OK [no-testkey]: тестовые ключи отсутствуют в прод-бандле (ТЗ 14.4).');
