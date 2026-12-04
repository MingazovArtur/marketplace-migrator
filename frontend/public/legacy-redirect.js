// СГЕНЕРИРОВАНО из tools/seo/redirect-map.json (tools/seo/build.mjs).
// НЕ редактировать руками: правьте карту и перегенерируйте сборкой
// `node tools/seo/build.mjs`. Дрифт ловят redirect-map.drift.test.mjs
// (npm test) и CI-шаг с git diff --exit-code (ревью Коммита 2, I3).
(function () {
  var h = location.hash;
  if (h.indexOf('#/') !== 0) return;
  var rest = h.slice(2), q = rest.indexOf('?');
  var path = q < 0 ? rest : rest.slice(q);
  var query = q < 0 ? '' : rest.slice(q);
  var pub = ['privacy','terms','help','verify-email','forgot-password','reset-password'];
  var base = pub.indexOf(path) >= 0 ? '/app/' : '/app/';
  location.replace(base + path + query);
})();
