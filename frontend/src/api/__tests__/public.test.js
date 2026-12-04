import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { publicApi, PublicApiError } from '../public';

/* Публичный API-модуль (Коммит 4): анонимные запросы БЕЗ кук и БЕЗ CSRF,
 * конверт ошибок {error:{code,message}} → PublicApiError{code, retryAfter},
 * beacon — sendBeacon с фолбэком fetch keepalive, падения молча. */

const OK_RESPONSE = (body) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });

const ERROR_RESPONSE = (status, code, message, headers = {}) =>
  new Response(JSON.stringify({ error: { code, message, details: {} } }), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });

describe('publicApi', () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    fetchMock.mockReset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('запросы идут без кук (credentials: omit) и без CSRF-заголовка', async () => {
    fetchMock.mockResolvedValue(OK_RESPONSE({ enabled: true }));
    await publicApi.getConfig();
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/public/config');
    expect(options.credentials).toBe('omit');
    expect(options.headers?.['X-CSRF-Token']).toBeUndefined();
  });

  it('uploadPreview шлёт FormData с file и target', async () => {
    fetchMock.mockResolvedValue(
      new Response(JSON.stringify({ token: 't1', payload: {} }), { status: 201 }),
    );
    const file = new File(['x'], 'wb.xlsx', { type: 'application/vnd.ms-excel' });
    await publicApi.uploadPreview(file, 'ozon');

    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/public/preview');
    expect(options.method).toBe('POST');
    expect(options.body).toBeInstanceOf(FormData);
    expect(options.body.get('target')).toBe('ozon');
    expect(options.body.get('file')).toBeInstanceOf(File);
  });

  it('конверт ошибки превращается в PublicApiError с code и Retry-After', async () => {
    fetchMock.mockResolvedValue(
      ERROR_RESPONSE(429, 'RATE_LIMITED', 'Лимит загрузок', { 'Retry-After': '600' }),
    );
    const err = await publicApi.uploadPreview(new File(['x'], 'a.csv'), 'ozon').catch((e) => e);
    expect(err).toBeInstanceOf(PublicApiError);
    expect(err.code).toBe('RATE_LIMITED');
    expect(err.status).toBe(429);
    expect(err.retryAfter).toBe(600);
    expect(err.message).toBe('Лимит загрузок');
  });

  it('claimPreview — единственный запрос С кукой и CSRF (auth-эндпоинт)', async () => {
    fetchMock.mockResolvedValue(OK_RESPONSE({ products_created: 3, products_updated: 1 }));
    document.cookie = 'csrf_token=abc; path=/';
    const res = await publicApi.claimPreview('tok');
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/public/preview/tok/claim');
    expect(options.method).toBe('POST');
    expect(options.credentials).toBe('include');
    expect(options.headers['X-CSRF-Token']).toBe('abc');
    expect(res.products_created).toBe(3);
    document.cookie = 'csrf_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT';
  });

  it('sendEvent: sendBeacon недоступен → fetch keepalive; падение глотается', async () => {
    fetchMock.mockRejectedValue(new TypeError('network'));
    // не должно бросить
    publicApi.sendEvent('preview_view', { token: 't', props: { a: 1 } });
    await new Promise((r) => setTimeout(r, 0));
    const [url, options] = fetchMock.mock.calls[0];
    expect(url).toContain('/api/public/event');
    expect(options.keepalive).toBe(true);
    expect(JSON.parse(options.body).event).toBe('preview_view');
  });
});
