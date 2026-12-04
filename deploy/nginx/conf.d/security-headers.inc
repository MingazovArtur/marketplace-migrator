# Базовые security-заголовки (С-6 постмортема ревью 03.12).
#
# Файл лежит в conf.d/ с расширением .inc: nginx грузит из conf.d/ только
# *.conf (include /etc/nginx/conf.d/*.conf в официальном образе), поэтому
# сам по себе он не активен — его подключают default.conf и https.conf
# строкой `include /etc/nginx/conf.d/security-headers.inc;`.
#
# ВАЖНО про наследование add_header: nginx наследует add_header уровня
# server ТОЛЬКО если в текущем location нет СВОИХ add_header. Поэтому файл
# подключается и на уровне server, и в каждом location со своими
# add_header (кэш-заголовки статики и /media/).
# always — ставить заголовок и на ответы 4xx/5xx, не только 2xx.

add_header X-Content-Type-Options "nosniff" always;
add_header X-Frame-Options "SAMEORIGIN" always;
add_header Referrer-Policy "strict-origin-when-cross-origin" always;
add_header Permissions-Policy "camera=(), microphone=(), geolocation=()" always;

# CSP подобрана под фронтенд: Vite-сборка без инлайн-скриптов, кроме ОДНОГО —
# legacy-redirect хэш-ссылок (Round 38): он разрешён точечным sha256-хэшем
# содержимого (не unsafe-inline — любой другой/изменённый инлайн-скрипт
# остаётся заблокированным). Скрипт генерируется из
# frontend/tools/seo/redirect-map.json; этот файл — та же копия в
# frontend/index.html. Смена карты меняет скрипт и хэш: гейт
# `node tools/seo/build.mjs` (CI) сверяет все три места и падает, пока хэш
# здесь не обновлён (ожидаемое значение печатается в сообщении об ошибке).
# Инлайн-стили (style={{...}} в React и <style> статических страниц)
# требуют 'unsafe-inline' в style-src; фото приходят через свой прокси
# и /media/ (img-src 'self' + data:/blob: для превью), API-запросы и SSE —
# только свой origin.
add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'sha256-w7ocl5PcBt5W/ul0CQZsXadvOSMGClno9xric1nL0Cg='; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'" always;
