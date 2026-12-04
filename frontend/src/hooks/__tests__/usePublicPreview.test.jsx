import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import { usePublicPreview, TOKEN_STORAGE_KEY } from '../usePublicPreview';

/* usePublicPreview (Коммит 4): машина состояний S0–S3 анонимного демо.
 * Мокаем модуль api/public целиком — хук не должен знать про fetch. */

vi.mock('../../api/public', () => ({
  publicApi: {
    getConfig: vi.fn(),
    uploadPreview: vi.fn(),
    getPreview: vi.fn(),
    changeTarget: vi.fn(),
    applyColumns: vi.fn(),
    sendEvent: vi.fn(),
  },
  PublicApiError: class PublicApiError extends Error {
    constructor(message, { code = '', status = 0, retryAfter = null } = {}) {
      super(message);
      this.code = code;
      this.status = status;
      this.retryAfter = retryAfter;
    }
  },
}));

import { publicApi, PublicApiError } from '../../api/public';

const PAYLOAD = (over = {}) => ({
  token: 'tok-1',
  source_platform: 'wildberries',
  target_platform: 'ozon',
  summary: { rows_total: 5, rows_parsed: 5, rows_skipped: 0, fill_pct: 80, ready_count: 4, blocked_count: 1, automapped_pct: 60 },
  issues: [],
  mapping: [],
  rules_applied: [],
  preview_rows: [],
  unknown_template: null,
  gate: { free_sku: 10, packs: [] },
  ...over,
});

describe('usePublicPreview (S0–S3)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    publicApi.getConfig.mockResolvedValue({ enabled: true, platforms: [], limits: { max_file_size_mb: 5, max_rows: 50, ttl_hours: 24 } });
    publicApi.sendEvent.mockImplementation(() => {});
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it('S0 → S1 → S2: успешная загрузка знакомого шаблона', async () => {
    publicApi.uploadPreview.mockResolvedValue({ token: 'tok-1', payload: PAYLOAD() });
    const { result } = renderHook(() => usePublicPreview());

    expect(result.current.stage).toBe('upload');

    let ok;
    await act(async () => {
      ok = await result.current.actions.upload(new File(['x'], 'wb.xlsx'), 'ozon');
    });
    expect(ok).toBe(true);
    expect(result.current.stage).toBe('value');
    expect(result.current.token).toBe('tok-1');
    expect(sessionStorage.getItem(TOKEN_STORAGE_KEY)).toBe('tok-1');
  });

  it('preview_view шлется ровно один раз на просмотр (ре-рендер не дублирует)', async () => {
    publicApi.uploadPreview.mockResolvedValue({ token: 'tok-1', payload: PAYLOAD() });
    const { result, rerender } = renderHook(() => usePublicPreview());

    await act(async () => {
      await result.current.actions.upload(new File(['x'], 'wb.xlsx'), 'ozon');
    });
    rerender();
    rerender();

    const views = publicApi.sendEvent.mock.calls.filter((c) => c[0] === 'preview_view');
    expect(views).toHaveLength(1);
    expect(views[0][1].token).toBe('tok-1');
  });

  it('unknown-шаблон → S2m mapping, preview_view не шлём до сборки карточек', async () => {
    publicApi.uploadPreview.mockResolvedValue({
      token: 'tok-2',
      payload: PAYLOAD({
        unknown_template: { headers: ['A', 'B'], suggested: { name: 'A' }, required_target_fields: ['name'] },
      }),
    });
    const { result } = renderHook(() => usePublicPreview());

    await act(async () => {
      await result.current.actions.upload(new File(['x'], 'x.csv'), 'ozon');
    });
    expect(result.current.stage).toBe('mapping');
    expect(publicApi.sendEvent).not.toHaveBeenCalled();

    publicApi.applyColumns.mockResolvedValue({ token: 'tok-2', payload: PAYLOAD() });
    await act(async () => {
      await result.current.actions.applyColumnMap({ name: 'A' });
    });
    expect(result.current.stage).toBe('value');
    expect(publicApi.sendEvent).toHaveBeenCalledWith('preview_view', expect.anything());
  });

  it('ошибки маппятся в человекочитаемые тексты: RATE_LIMITED c Retry-After', async () => {
    publicApi.uploadPreview.mockRejectedValue(
      new PublicApiError('Лимит загрузок: не более 5 в сутки', {
        code: 'RATE_LIMITED',
        status: 429,
        retryAfter: 600,
      }),
    );
    const { result } = renderHook(() => usePublicPreview());

    let ok;
    await act(async () => {
      ok = await result.current.actions.upload(new File(['x'], 'wb.xlsx'), 'ozon');
    });
    expect(ok).toBe(false);
    expect(result.current.error.code).toBe('RATE_LIMITED');
    expect(result.current.error.fatal).toBe(true); // сброс в S0
    expect(result.current.error.retryAfter).toBe(600);
    expect(result.current.error.message).toContain('Повторите');
    expect(result.current.stage).toBe('upload');
  });

  it('SESSION_EXPIRED при resume: тихая очистка токена и возврат в S0', async () => {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, 'tok-old');
    publicApi.getPreview.mockRejectedValue(
      new PublicApiError('Сессия истекла', { code: 'SESSION_EXPIRED', status: 410 }),
    );
    const { result } = renderHook(() => usePublicPreview());

    let restored;
    await act(async () => {
      restored = await result.current.actions.resume();
    });
    expect(restored).toBe(false);
    expect(result.current.stage).toBe('upload');
    expect(sessionStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
    expect(result.current.error).toBeNull(); // тихий сброс, без страшилок
  });

  it('resume с живым токеном восстанавливает S2', async () => {
    sessionStorage.setItem(TOKEN_STORAGE_KEY, 'tok-live');
    publicApi.getPreview.mockResolvedValue({ token: 'tok-live', payload: PAYLOAD() });
    const { result } = renderHook(() => usePublicPreview());

    await act(async () => {
      await result.current.actions.resume();
    });
    expect(result.current.stage).toBe('value');
    expect(result.current.token).toBe('tok-live');
  });

  it('смена цели пересчитывает payload (S2, busy в полёте)', async () => {
    publicApi.uploadPreview.mockResolvedValue({ token: 'tok-1', payload: PAYLOAD() });
    publicApi.changeTarget.mockResolvedValue({
      token: 'tok-1',
      payload: PAYLOAD({ target_platform: 'yandex' }),
    });
    const { result } = renderHook(() => usePublicPreview());

    await act(async () => {
      await result.current.actions.upload(new File(['x'], 'wb.xlsx'), 'ozon');
    });
    await act(async () => {
      await result.current.actions.changeTarget('yandex');
    });
    expect(publicApi.changeTarget).toHaveBeenCalledWith('tok-1', 'yandex');
    expect(result.current.payload.target_platform).toBe('yandex');
  });

  it('gate_click — beacon при открытии гейта; reset чистит token и stage', async () => {
    publicApi.uploadPreview.mockResolvedValue({ token: 'tok-1', payload: PAYLOAD() });
    const { result } = renderHook(() => usePublicPreview());

    await act(async () => {
      await result.current.actions.upload(new File(['x'], 'wb.xlsx'), 'ozon');
    });
    act(() => {
      result.current.actions.openGate();
    });
    expect(result.current.gateOpen).toBe(true);
    expect(publicApi.sendEvent).toHaveBeenCalledWith('gate_click', expect.anything());

    act(() => {
      result.current.actions.reset();
    });
    expect(result.current.stage).toBe('upload');
    expect(result.current.token).toBeNull();
    expect(sessionStorage.getItem(TOKEN_STORAGE_KEY)).toBeNull();
  });
});
