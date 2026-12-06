/* Единственный рендерер canonical legacy-redirect-скрипта (ревью Коммита 2,
 * I3/3.4: «карта pub-страниц живёт в двух местах» — устранено;
 * Коммит 6 — per-page базы: legal/help ушли на статические страницы корня).
 *
 * Источник правды — tools/seo/redirect-map.json. Всё остальное — артефакты
 * генерации, руками не правятся:
 *   1. frontend/public/legacy-redirect.js — пишет build.mjs (и он же
 *      копируется в dist-seo/); раздаётся с корня сайта как
 *      /legacy-redirect.js (regex-location nginx для .js) и попадает в
 *      dist/ при vite build (public/ копируется целиком);
 *   2. frontend/index.html и страницы dist-seo (layout.mjs) подключают
 *      артефакт тегом <script src="/legacy-redirect.js"> — синхронного,
 *      в <head>: редирект обязан сработать до старта SPA.
 *
 * Дрифт (правка карты без перегенерации артефакта) ловят два гейта:
 *   - vitest-тест redirect-map.drift.test.mjs (npm test, см. vitest.config.js);
 *   - CI-шаг «Дрифт-гейт»: node tools/seo/build.mjs && git diff --exit-code.
 */

/* Аудит R51-11 (Н-7 ревью): значения карты управляемые, но появление
 * кавычки/бэкслэша в redirect-map.json ломало бы артефакт (и позволяло
 * бы инъекцию в JS-строку). Экранируем всегда — дрифт-гейт ловит только
 * расхождение артефакта с картой, не инъекцию. */
const sq = (v) => `'${String(v).replace(/([\\'])/g, '\\$1')}'`;

/** Тело скрипта (без шапки-комментария) — как раньше шло инлайном в index.html. */
export function renderRedirectScript(m) {
  const pubMap = Object.entries(m.public)
    .map(([page, base]) => `${sq(page)}: ${sq(base)}`)
    .join(', ');
  return [
    '(function () {',
    '  var h = location.hash;',
    "  if (h.indexOf('#/') !== 0) return;",
    '  var rest = h.slice(2), q = rest.indexOf(\'?\');',
    '  var path = q < 0 ? rest : rest.slice(0, q);',
    "  var query = q < 0 ? '' : '?' + rest.slice(q + 1);",
    `  var pub = { ${pubMap} };`,
    `  var base = pub[path] || ${sq(m.app_base)};`,
    '  location.replace(base + path + query);',
    '})();',
  ].join('\n');
}

const HEADER = [
  '// СГЕНЕРИРОВАНО из tools/seo/redirect-map.json (tools/seo/build.mjs).',
  '// НЕ редактировать руками: правьте карту и перегенерируйте сборкой',
  '// `node tools/seo/build.mjs`. Дрифт ловят redirect-map.drift.test.mjs',
  '// (npm test) и CI-шаг с git diff --exit-code (ревью Коммита 2, I3).',
].join('\n');

/** Полное содержимое артефакта public/legacy-redirect.js (шапка + тело). */
export function renderRedirectArtifact(m) {
  return `${HEADER}\n${renderRedirectScript(m)}\n`;
}
