import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import { useConstructor, CONSTRUCTOR_TOKEN_KEY } from '../useConstructor';

/* useConstructor (Коммит 16): площадка → категория → форма → карточки →
 * валидация. Мокаем api/constructor целиком — хук не знает про fetch.
 *
 * Реальные таймеры (debounce категорий 300 мс / автосейв 1200 мс) —
 * waitFor с запасным timeout пережидает их без фейковых часов. */

vi.mock('../../api/constructor', () => ({
  constructorApi: {
    getPlatforms: vi.fn(),
    getCategories: vi.fn(),
    getForm: vi.fn(),
    startSession: vi.fn(),
    getSession: vi.fn(),
    saveSessionCards: vi.fn(),
    validateCards: vi.fn(),
    claimSession: vi.fn(),
    listCards: vi.fn(),
    createCard: vi.fn(),
    getCard: vi.fn(),
    patchCard: vi.fn(),
    deleteCard: vi.fn(),
    validateByIds: vi.fn(),
  },
  ConstructorApiError: class ConstructorApiError extends Error {
    constructor(message, { code = '', status = 0, retryAfter = null } = {}) {
      super(message);
      this.code = code;
      this.status = status;
      this.retryAfter = retryAfter;
    }
  },
}));

import { constructorApi } from '../../api/constructor';

const PLATFORMS = {
  platforms: [
    { id: 'ozon', name: 'Ozon', enabled: true },
    { id: 'wildberries', name: 'Wildberries', enabled: true },
    { id: 'kaspi', name: 'Kaspi.kz', enabled: false, reason: 'после релиза' },
  ],
  limits: { max_cards: 3, ttl_hours: 24, sessions_per_day: 5 },
};

const CATEGORY = { code: '17028480', name: 'Чайники и термопоты', path: 'Дом > Чайники и термопоты' };

const FORM = (over = {}) => ({
  platform: 'ozon',
  category_code: '17028480',
  category_name: 'Чайники и термопоты',
  notes: [],
  fields: [
    { code: 'name', label: 'Название товара', type: 'string', mandatory: true, group: 'basic' },
    { code: 'price', label: 'Цена, ₽', type: 'number', mandatory: true, group: 'basic' },
    { code: 'package_weight_grams', label: 'Вес в упаковке, г', type: 'number', group: 'package' },
    {
      code: '17028481', label: 'Тип', type: 'enum', mandatory: true,
      group: 'attributes', values: ['Чайник', 'Термопот'],
    },
  ],
  ...over,
});

/* Ждём платформу → debounce категорий (реальные 300 мс) → форма */
async function reachForm(result) {
  await waitFor(() => expect(result.current.platform).toBe('ozon'));
  await waitFor(
    () => expect(result.current.categories.items.length).toBeGreaterThan(0),
    { timeout: 4000 },
  );
  await act(async () => {
    await result.current.selectCategory(result.current.categories.items[0]);
  });
  await waitFor(() => expect(result.current.form).not.toBeNull(), { timeout: 4000 });
}

describe('useConstructor (Коммит 16)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    constructorApi.getPlatforms.mockResolvedValue(PLATFORMS);
    constructorApi.getCategories.mockResolvedValue({
      platform: 'ozon', q: '', total: 1, categories: [CATEGORY],
    });
    constructorApi.getForm.mockResolvedValue(FORM());
    constructorApi.startSession.mockResolvedValue({
      token: 'stok-1', cards: [], limits: PLATFORMS.limits,
    });
    constructorApi.saveSessionCards.mockResolvedValue({ token: 'stok-1', cards: [] });
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it('грузит площадки и подставляет первую доступную (kaspi disabled остаётся в списке)', async () => {
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));

    await waitFor(() => expect(result.current.platforms).toHaveLength(3));
    expect(result.current.platform).toBe('ozon');
    expect(result.current.platforms[2].enabled).toBe(false);
    expect(result.current.limits.max_cards).toBe(3);
  });

  it('категории ищутся с debounce, форма грузится по выбору', async () => {
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));

    await waitFor(() => expect(result.current.platform).toBe('ozon'));
    await act(async () => {
      result.current.setCategorySearch('чайник');
    });
    await waitFor(
      () => expect(constructorApi.getCategories).toHaveBeenCalledWith('ozon', 'чайник', 50),
      { timeout: 4000 },
    );

    await act(async () => {
      await result.current.selectCategory(CATEGORY);
    });
    expect(result.current.category.code).toBe('17028480');
    await waitFor(() => expect(result.current.form.fields).toHaveLength(4), { timeout: 4000 });
  });

  it('аноним: первая карточка создаёт сессию, карточка попадает в список', async () => {
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await reachForm(result);

    await act(async () => {
      await result.current.addCard();
    });
    expect(constructorApi.startSession).toHaveBeenCalledTimes(1);
    expect(sessionStorage.getItem(CONSTRUCTOR_TOKEN_KEY)).toBe('stok-1');
    expect(result.current.cards).toHaveLength(1);
    expect(result.current.activeCard.name).toBe(''); // пустая карточка формы
    expect(result.current.activeCard.attributes).toEqual({});
  });

  it('аноним: автосейв кладёт карточки сессии (debounce 1,2 с)', async () => {
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await reachForm(result);
    await act(async () => {
      await result.current.addCard();
    });

    await act(async () => {
      result.current.updateCard(result.current.activeCardId, { name: 'Чайник X1', price: 1990 });
    });
    await waitFor(() => expect(constructorApi.saveSessionCards).toHaveBeenCalled(), {
      timeout: 6000,
    });
    const arg = constructorApi.saveSessionCards.mock.calls[0];
    expect(arg[0]).toBe('stok-1');
    expect(arg[1][0].name).toBe('Чайник X1');
  });

  it('аноним: 4-я карточка не создаётся (лимит 3 + честный текст)', async () => {
    const notify = vi.fn();
    const { result } = renderHook(() =>
      useConstructor({ isAuthenticated: false, onNotify: notify }),
    );
    await reachForm(result);

    for (let i = 0; i < 4; i += 1) {
      // eslint-disable-next-line no-await-in-loop
      await act(async () => {
        await result.current.addCard();
      });
    }
    expect(result.current.cards).toHaveLength(3);
    expect(notify).toHaveBeenCalledWith(expect.stringContaining('зарегистрируйтесь'));
  });

  it('аноним: валидация инлайн — ошибки вешаются на карточку по имени', async () => {
    constructorApi.validateCards.mockResolvedValue({
      platform: 'ozon', total: 1, ready: 0,
      results: [
        { id: null, name: 'Чайник X1', issues: [{ field: 'photos', level: 'error', message: 'Нет фото' }] },
      ],
    });
    const notify = vi.fn();
    const { result } = renderHook(() =>
      useConstructor({ isAuthenticated: false, onNotify: notify }),
    );
    await reachForm(result);
    await act(async () => {
      await result.current.addCard();
    });
    await act(async () => {
      result.current.updateCard(result.current.activeCardId, { name: 'Чайник X1', price: 100 });
    });

    await act(async () => {
      await result.current.validateAll();
    });
    expect(constructorApi.validateCards).toHaveBeenCalledWith('ozon', [
      expect.objectContaining({ name: 'Чайник X1' }),
    ]);
    expect(result.current.validation.ready).toBe(0);
    expect(result.current.issuesByCard.get('Чайник X1')).toHaveLength(1);
  });

  it('аноним с сессией: claim переносит карточки и чистит токен', async () => {
    constructorApi.claimSession.mockResolvedValue({ cards_created: 2, cards_skipped: 0 });
    constructorApi.listCards.mockResolvedValue({
      cards: [{ id: 101, name: 'A', platform: 'ozon' }], total: 1,
    });
    const notify = vi.fn();
    const { result } = renderHook(() =>
      useConstructor({ isAuthenticated: false, onNotify: notify }),
    );
    await reachForm(result);
    await act(async () => {
      await result.current.addCard(); // создаст сессию stok-1
    });

    let ok;
    await act(async () => {
      ok = await result.current.claimToAccount();
    });
    expect(ok).toBe(true);
    expect(constructorApi.claimSession).toHaveBeenCalledWith('stok-1');
    expect(sessionStorage.getItem(CONSTRUCTOR_TOKEN_KEY)).toBeNull();
    expect(notify).toHaveBeenCalledWith(expect.stringContaining('Перенесено карточек: 2'));
  });

  it('410 сессии: токен вычищается, карточки сбрасываются', async () => {
    sessionStorage.setItem(CONSTRUCTOR_TOKEN_KEY, 'stok-dead');
    const { ConstructorApiError } = await import('../../api/constructor');
    constructorApi.getSession.mockRejectedValue(
      new ConstructorApiError('Сессия истекла', { code: 'SESSION_EXPIRED', status: 410 }),
    );
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await waitFor(() => expect(result.current.sessionToken).toBeNull());
    expect(sessionStorage.getItem(CONSTRUCTOR_TOKEN_KEY)).toBeNull();
    expect(result.current.cards).toEqual([]);
  });

  it('авторизован: карточки аккаунта грузятся списком, сессия не создаётся', async () => {
    constructorApi.listCards.mockResolvedValue({
      cards: [
        { id: 7, name: 'Термос', platform: 'ozon', category_name: 'Термосы' },
        { id: 8, name: 'Кружка', platform: 'ozon', category_name: 'Термосы' },
      ],
      total: 2,
    });
    const { result } = renderHook(() => useConstructor({ isAuthenticated: true }));
    await waitFor(() => expect(result.current.cards).toHaveLength(2));
    expect(result.current.activeCardId).toBe(7);
    expect(constructorApi.startSession).not.toHaveBeenCalled();
  });

  /* ---------- Коммит 16.1: SEO-заход ?target=…&utm_campaign=… ---------- */

  it('16.1: ?target=wildberries предвыбирает площадку с SEO-страницы', async () => {
    // Порядок конфига: ozon первым; target должен перевесить дефолт
    window.history.replaceState({}, '', '/constructor?target=wildberries&utm_source=seo');
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await waitFor(() => expect(result.current.platform).toBe('wildberries'));
  });

  it('16.1: target выключенной площадки (kaspi) игнорируется — берётся первая доступная', async () => {
    window.history.replaceState({}, '', '/constructor?target=kaspi');
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await waitFor(() => expect(result.current.platform).toBe('ozon'));
  });

  it('16.1: мусорный target не ломает выбор (первая доступная)', async () => {
    window.history.replaceState({}, '', '/constructor?target=<script>alert(1)</script>');
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await waitFor(() => expect(result.current.platform).toBe('ozon'));
  });

  it('16.1: utm-метки уходят в startSession → props constructor_session_start', async () => {
    window.history.replaceState(
      {},
      '',
      '/constructor?target=ozon&utm_source=seo&utm_campaign=konstruktor-ozon',
    );
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await reachForm(result);
    // сессия ленивая — стартует при первой карточке
    await act(async () => {
      await result.current.addCard();
    });
    expect(constructorApi.startSession).toHaveBeenCalledWith({
      utm_source: 'seo',
      utm_campaign: 'konstruktor-ozon',
    });
  });

  it('16.1: без utm startSession вызывается без тела', async () => {
    window.history.replaceState({}, '', '/constructor');
    const { result } = renderHook(() => useConstructor({ isAuthenticated: false }));
    await reachForm(result);
    await act(async () => {
      await result.current.addCard();
    });
    expect(constructorApi.startSession).toHaveBeenCalledWith(null);
  });
});
