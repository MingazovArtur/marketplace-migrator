#!/usr/bin/env node
/* Гейт ТЗ 14.2: в пользовательских компонентах Uzum нет технических строк.
 *
 * Запрещены (включая комментарии): X-Request-Id, «контракт-тест», DRY-RUN,
 * SKU_UPDATE, confirm_guards, ledger. Технические детали допустимы только в
 * свёрнутом блоке «Детали для поддержки» — единственный файл, где разрешён
 * литерал X-Request-Id, SupportDetailsBlock.jsx (подпись строки деталей).
 *
 * Сканируются: src/components/uzum/** (без *.test.*) + общие пользовательские
 * блоки uzum-флоу (PlatformConnections, ExportModal). Слой api/ не сканируется:
 * идентификаторы кодов/полей — не пользовательский текст.
 *
 * Запуск: node tools/check-uzum-plain-copy.mjs (CI, до npm ci — падает быстро). */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');

const TARGET_DIRS = [join(root, 'src', 'components', 'uzum')];
const EXTRA_FILES = [
  join(root, 'src', 'components', 'profile', 'PlatformConnections.jsx'),
  join(root, 'src', 'components', 'export', 'ExportModal.jsx'),
];
const ALLOW_X_REQUEST_ID = new Set(['src/components/uzum/SupportDetailsBlock.jsx']);

const FORBIDDEN = [
  { re: /\bx-request-id\b/i, label: 'X-Request-Id' },
  { re: /контракт-тест/i, label: 'контракт-тест' },
  { re: /\bdry-run\b/i, label: 'DRY-RUN' },
  { re: /\bsku_update\b/i, label: 'SKU_UPDATE' },
  { re: /\bconfirm_guards\b/i, label: 'confirm_guards' },
  { re: /\bledger\b/i, label: 'ledger' },
];

const collect = (dir, acc) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) collect(p, acc);
    else if (/\.(jsx|js)$/.test(name) && !/\.test\.(jsx|js)$/.test(name)) acc.push(p);
  }
};

const files = [];
for (const d of TARGET_DIRS) collect(d, files);
files.push(...EXTRA_FILES);

const rel = (p) => p.slice(root.length + 1).replace(/\\/g, '/');

let failures = 0;
for (const f of files) {
  const r = rel(f);
  const text = readFileSync(f, 'utf8');
  for (const { re, label } of FORBIDDEN) {
    if (label === 'X-Request-Id' && ALLOW_X_REQUEST_ID.has(r)) continue;
    if (re.test(text)) {
      failures += 1;
      console.error(
        `ОШИБКА [uzum-plain-copy]: ${r} содержит «${label}». ` +
          'Технические строки допустимы только в свёрнутом блоке «Детали для поддержки» ' +
          '(SupportDetailsBlock).',
      );
    }
  }
}

if (failures) {
  console.error(`Гейт uzum-plain-copy: ${failures} нарушений (см. ТЗ 14.2, таблица замен).`);
  process.exit(1);
}

console.log('OK [uzum-plain-copy]: запрещённые строки отсутствуют (ТЗ 14.2).');
