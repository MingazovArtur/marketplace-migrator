#!/usr/bin/env node
/* CI-гейт (Round 38, коммит 1 «SEO-инфра»): в frontend/src не должно
 * остаться литералов '#/' — хэш-навигация полностью вычищена переходом
 * на BrowserRouter. Гэйт ловит и рабочие ссылки, и комментарии-пояснения
 * (которых, по договорённости, в src быть не должно).
 *
 * НЕ сканирует: index.html и public/legacy-redirect.js (там легально
 * живёт сгенерированный redirect-скрипт — артефакт из redirect-map.json,
 * ревью Коммита 2, I3), tools/ (генератор — его территория) и
 * node_modules/dist.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, extname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url)); // frontend/tools
const FRONTEND = dirname(HERE);
const SRC = join(FRONTEND, 'src');
const EXTS = new Set(['.js', '.jsx', '.ts', '.tsx', '.css', '.scss', '.json']);

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      walk(p, out);
    } else if (EXTS.has(extname(name))) {
      out.push(p);
    }
  }
  return out;
}

const hits = [];
for (const file of walk(SRC)) {
  const lines = readFileSync(file, 'utf8').split('\n');
  lines.forEach((line, i) => {
    if (line.includes('#/')) {
      hits.push(`  ${relative(FRONTEND, file)}:${i + 1}  ${line.trim()}`);
    }
  });
}

if (hits.length) {
  console.error('Гейт #/ провален — в frontend/src остались хэш-ссылки:');
  console.error(hits.join('\n'));
  console.error('Хэш-навигация вычищена (BrowserRouter): замените на <Link to=…> / navigate(…).');
  process.exit(1);
}

console.log('OK: литералов "#/" в frontend/src нет');
