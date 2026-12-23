/* ТЗ 14.4: тестовые ключи — только в dev-окружении.
 *
 * Механика: обе карты (DEV/PROD) объявлены явно, а выбор — константа
 * `DEV ? … : …` на уровне модуля. Vite/rollup заменяет
 * import.meta.env.DEV на false при прод-сборке, условие сворачивается и
 * DEV-карта с тестовыми значениями выпадает из бандла (гейт
 * tools/check-no-testkey-in-bundle.mjs проверяет собранные assets).
 *
 * Аналогично KEY_PLACEHOLDER/YML_PLACEHOLDER: константы, а не функции,
 * чтобы тестовые значения не жили в телах функций.
 *
 * prodHint/keyPlaceholder/ymlPlaceholder (с параметром dev) оставлены
 * только для юнит-тестов прод-ветки: приложением не используются и
 * tree-shake'ятся из бандла. */

const DEV = !!(import.meta.env && import.meta.env.DEV);

const DEV_HINTS = {
  ozon: 'Тест: test:test · Реальный API: CLIENT_ID:API_KEY',
  wildberries: 'Тест: mock_wb_key (демо-режим) · Реальный API: API-ключ Wildberries',
  yandex: 'Тест: test:test · API: campaign_id:oauth_token · или ссылка на YML-фид',
  magnit:
    'Магнит Маркет: только XLSX из личного кабинета, лист «SKU». Цен в файле нет — задайте их после импорта через «Редактировать».',
  megamarket:
    'Мегамаркет: импорт по ссылке на YML-фид (https://...) или загрузка XLSX/CSV файла карточек товаров из личного кабинета.',
  holodilnik:
    'Холодильник.ру: импорт по ссылке на YML-фид (https://...) или загрузка прайс-листа XLSX/CSV.',
  aliexpress:
    'AliExpress: импорт по ссылке на YML-фид (https://...) или загрузка XLSX/CSV шаблона массовых операций из личного кабинета.',
};

/* Prod-варианты: без тестовых значений + общий путь «где взять ключ» */
const PROD_HINTS = {
  ozon: 'Реальный API: CLIENT_ID:API_KEY. Ключ создаётся в кабинете площадки: настройки → API-ключи.',
  wildberries:
    'Реальный API: API-ключ Wildberries. Ключ создаётся в кабинете площадки: настройки → API-ключи.',
  yandex:
    'API: campaign_id:oauth_token · или ссылка на YML-фид. Ключ создаётся в кабинете площадки: настройки → API-ключи.',
  magnit:
    'Магнит Маркет: только XLSX из личного кабинета, лист «SKU». Цен в файле нет — задайте их после импорта через «Редактировать».',
  megamarket:
    'Мегамаркет: импорт по ссылке на YML-фид (https://...) или загрузка XLSX/CSV файла карточек товаров из личного кабинета.',
  holodilnik:
    'Холодильник.ру: импорт по ссылке на YML-фид (https://...) или загрузка прайс-листа XLSX/CSV.',
  aliexpress:
    'AliExpress: импорт по ссылке на YML-фид (https://...) или загрузка XLSX/CSV шаблона массовых операций из личного кабинета.',
};

export const isDevKeyHints = () => DEV;

export const hintFor = (platform) => {
  const map = DEV ? DEV_HINTS : PROD_HINTS;
  return map[platform] || map.ozon;
};

export const KEY_PLACEHOLDER = DEV ? 'test:test' : 'Ключ площадки';
export const YML_PLACEHOLDER = DEV ? 'test:test или https://.../yml.xml' : 'https://.../yml.xml';

/* ==================== Только для юнит-тестов (не используется приложением) ==================== */

export const PROD_KEY_HINT = 'Ключ создаётся в кабинете площадки: настройки → API-ключи';

export function prodHint(hint, dev = DEV) {
  if (dev) return hint;
  const rest = String(hint)
    .split(' · ')
    .filter((segment) => !segment.startsWith('Тест:') && !segment.includes('mock_wb_key'))
    .join(' · ')
    .trim();
  return rest || PROD_KEY_HINT;
}

export function keyPlaceholder(dev = DEV) {
  return dev ? 'test:test' : 'Ключ площадки';
}

export function ymlPlaceholder(dev = DEV) {
  return dev ? 'test:test или https://.../yml.xml' : 'https://.../yml.xml';
}
