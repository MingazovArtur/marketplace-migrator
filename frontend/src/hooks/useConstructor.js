import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { constructorApi, ConstructorApiError } from '../api/constructor';

/**
 * useConstructor — состояние конструктора карточки (Коммит 16).
 *
 * Поток: площадка → категория (поиск) → форма из спеков → карточки
 * (канонические поля + атрибуты) → валидация → выгрузка/перенос.
 *
 * Два контура хранения:
 *  - АНОНИМ: карточки в Redis-сессии (≤3, TTL 24 ч), токен в
 *    sessionStorage (mm_constr_token); после входа — claim в аккаунт.
 *  - АВТОРИЗОВАН: карточки сразу товарами аккаунта (POST /cards при
 *    первом сохранении, дальше PATCH по id — autosave).
 *
 * Валидация — те же правила, что у экспорта: ошибки блокируют выгрузку,
 * предупреждения показываются amber-чипами. Выгрузка — существующий
 * контур exports.exportXlsxV2 (квота/макро-гейты внутри).
 */

export const CONSTRUCTOR_TOKEN_KEY = 'mm_constr_token';
const AUTOSAVE_DELAY_MS = 1200;

export function useConstructor({ isAuthenticated, onNotify } = {}) {
  const [config, setConfig] = useState(null); // {platforms, limits}
  const [platform, setPlatform] = useState(''); // выбранный id площадки
  const [categorySearch, setCategorySearch] = useState('');
  const [categories, setCategories] = useState({ items: [], total: 0, loading: false });
  const [category, setCategory] = useState(null); // {code, name, path}
  const [form, setForm] = useState(null); // {fields, notes, category_*}
  const [formLoading, setFormLoading] = useState(false);

  const [cards, setCards] = useState([]); // массив карточек-черновиков
  const [activeCardId, setActiveCardId] = useState(null);
  const [sessionToken, setSessionToken] = useState(null);
  const [validation, setValidation] = useState(null); // {results, ready, total}
  const [busy, setBusy] = useState(false); // валидация/экспорт/claim
  const [error, setError] = useState(null); // {code, message}

  const cardSeqRef = useRef(0); // локальные id новых карточек (c1, c2…)
  const saveTimerRef = useRef(null);
  const cardsRef = useRef(cards);
  const platformRef = useRef(platform);
  const tokenRef = useRef(sessionToken);
  cardsRef.current = cards;
  platformRef.current = platform;
  tokenRef.current = sessionToken;

  /* Коммит 16.1: ?target={platform}&utm_source=seo&utm_campaign=konstruktor-{platform}
   * с SEO-страниц конструктора. Читаем ОДИН раз при маунте (до очистки
   * query из history) в ref: utm пригодится при ленивом старте сессии
   * (создаётся при первой карточке, не при заходе), target — при загрузке
   * конфига площадок. */
  const seoRef = useRef(null);
  if (seoRef.current === null) {
    let target = '';
    let utm = null;
    try {
      const params = new URLSearchParams(window.location.search);
      const t = params.get('target');
      const source = params.get('utm_source');
      const campaign = params.get('utm_campaign');
      if (t && /^[a-z]+$/.test(t)) target = t;
      if (source || campaign) {
        utm = {};
        if (source) utm.utm_source = String(source).slice(0, 64);
        if (campaign) utm.utm_campaign = String(campaign).slice(0, 128);
      }
    } catch {
      /* нет URLSearchParams — предвыбора не будет */
    }
    seoRef.current = { target, utm };
  }

  const notify = useCallback(
    (msg) => (onNotify ? onNotify(msg) : setError({ message: String(msg) })),
    [onNotify]
  );

  const fail = useCallback((e, fallback = 'Не получилось — попробуйте ещё раз') => {
    setError(
      e instanceof ConstructorApiError
        ? { code: e.code, message: e.message, retryAfter: e.retryAfter }
        : { message: e?.message || fallback }
    );
  }, []);

  const limits = config?.limits || { max_cards: 3, ttl_hours: 24, sessions_per_day: 5 };
  const platforms = config?.platforms || [];

  /* ---------- Конфиг (площадки + лимиты) ---------- */
  useEffect(() => {
    let cancelled = false;
    constructorApi
      .getPlatforms()
      .then((cfg) => {
        if (cancelled) return;
        setConfig(cfg);
        // Коммит 16.1: предвыбор площадки с SEO-страницы (?target=ozon) —
        // только если площадка реально доступна (enabled); выключенный
        // uzum-фича-флаг не подсвечиваем, молча берём первую доступную
        const seoTarget = seoRef.current?.target;
        const fromSeo = seoTarget
          ? cfg.platforms.find((p) => p.enabled && p.id === seoTarget)
          : null;
        const first = fromSeo || cfg.platforms.find((p) => p.enabled);
        if (first) setPlatform((prev) => prev || first.id);
      })
      .catch((e) => !cancelled && fail(e, 'Не удалось загрузить площадки'));
    return () => {
      cancelled = true;
    };
  }, [fail]);

  /* ---------- Анонимная сессия / карточки аккаунта ---------- */
  const loadAccountCards = useCallback(async () => {
    try {
      const { cards: list } = await constructorApi.listCards();
      setCards(list);
      if (list.length > 0 && !list.find((c) => c.id === activeCardId)) {
        setActiveCardId(list[0].id);
      } else if (list.length === 0) {
        setActiveCardId(null);
      }
    } catch (e) {
      fail(e, 'Не удалось загрузить карточки');
    }
  }, [activeCardId, fail]);

  const resumeSession = useCallback(async (token) => {
    try {
      const sess = await constructorApi.getSession(token);
      setSessionToken(token);
      // серверный санитайз снимает локальные id — восстанавливаем,
      // иначе список карточек и форма теряют активный элемент
      const restored = (sess.cards || []).map((c) => ({
        ...c,
        id: c.id || `c${++cardSeqRef.current}`,
      }));
      setCards(restored);
      if (restored.length > 0) setActiveCardId(restored[0].id);
      return true;
    } catch (e) {
      if (e?.status === 410) {
        try {
          sessionStorage.removeItem(CONSTRUCTOR_TOKEN_KEY);
        } catch {
          /* noop */
        }
      }
      return false;
    }
  }, []);

  const startSession = useCallback(async () => {
    try {
      // Коммит 16.1: utm-метки захода (SEO-страница) — в props события
      // constructor_session_start на бэкенде (замер источника воронки)
      const sess = await constructorApi.startSession(seoRef.current?.utm || null);
      setSessionToken(sess.token);
      try {
        sessionStorage.setItem(CONSTRUCTOR_TOKEN_KEY, sess.token);
      } catch {
        /* приватный режим браузера — сессия переживёт только перезагрузку в памяти */
      }
      return sess.token;
    } catch (e) {
      fail(e, 'Не удалось начать сессию конструктора');
      return null;
    }
  }, [fail]);

  /* Маунт: аноним — resume/создание сессии; авторизован — карточки аккаунта */
  useEffect(() => {
    if (isAuthenticated) {
      loadAccountCards();
      return undefined;
    }
    let cancelled = false;
    (async () => {
      let token = null;
      try {
        token = sessionStorage.getItem(CONSTRUCTOR_TOKEN_KEY);
      } catch {
        token = null;
      }
      if (token && (await resumeSession(token))) return;
      if (!cancelled && !token) {
        /* сессию создаём лениво — при первой карточке (экономим суточный
           лимит 5 сессий/IP для тех, кто просто смотрит страницу) */
        setSessionToken(null);
        setCards([]);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated]);

  /* ---------- Категории: поиск ---------- */
  useEffect(() => {
    if (!platform) return undefined;
    let cancelled = false;
    setCategories((s) => ({ ...s, loading: true }));
    const t = setTimeout(() => {
      constructorApi
        .getCategories(platform, categorySearch, 50)
        .then((body) => {
          if (cancelled) return;
          setCategories({ items: body.categories || [], total: body.total || 0, loading: false });
        })
        .catch((e) => {
          if (cancelled) return;
          setCategories({ items: [], total: 0, loading: false });
          fail(e, 'Не удалось загрузить категории');
        });
    }, 300); // debounce поиска
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [platform, categorySearch, fail]);

  /* ---------- Форма категории ---------- */
  const loadForm = useCallback(
    async (platformId, categoryCode) => {
      setFormLoading(true);
      try {
        const body = await constructorApi.getForm(platformId, categoryCode);
        setForm(body);
        return body;
      } catch (e) {
        fail(e, 'Не удалось загрузить форму категории');
        return null;
      } finally {
        setFormLoading(false);
      }
    },
    [fail]
  );

  const selectCategory = useCallback(
    async (cat) => {
      setCategory(cat);
      setValidation(null);
      if (cat) await loadForm(platform, cat.code);
    },
    [platform, loadForm]
  );

  /* ---------- Карточки ---------- */

  const newCard = useCallback(
    (platformId, cat, formData) => ({
      id: `c${++cardSeqRef.current}`,
      platform: platformId,
      category_code: cat?.code || '',
      category_name: cat?.name || '',
      attributes: {},
      attr_names: {},
      ...emptyCanonValues(formData?.fields),
    }),
    []
  );

  const addCard = useCallback(async () => {
    setError(null);
    if (!form || !category) {
      notify('Сначала выберите площадку и категорию');
      return;
    }
    if (cards.length >= limits.max_cards && !isAuthenticated) {
      notify(
        `В анонимном режиме не больше ${limits.max_cards} карточек — зарегистрируйтесь, чтобы создавать без ограничений`
      );
      return;
    }
    let token = tokenRef.current;
    if (!isAuthenticated && !token) {
      token = await startSession();
      if (!token) return;
    }
    const card = newCard(platformRef.current, category, form);
    const next = [...cardsRef.current, card];
    setCards(next);
    setActiveCardId(card.id);
  }, [
    form,
    category,
    cards.length,
    limits.max_cards,
    isAuthenticated,
    notify,
    newCard,
    startSession,
  ]);

  const activeCard = useMemo(
    () => cards.find((c) => c.id === activeCardId) || null,
    [cards, activeCardId]
  );

  const updateCard = useCallback((cardId, patch) => {
    setCards((list) => list.map((c) => (c.id === cardId ? { ...c, ...patch } : c)));
  }, []);

  const removeCard = useCallback(
    async (cardId) => {
      const card = cardsRef.current.find((c) => c.id === cardId);
      setCards((list) => list.filter((c) => c.id !== cardId));
      if (activeCardId === cardId) {
        const rest = cardsRef.current.filter((c) => c.id !== cardId);
        setActiveCardId(rest.length ? rest[0].id : null);
      }
      setValidation(null);
      // удалённая карточка аккаунта — удаляем и на сервере
      if (isAuthenticated && card && Number.isInteger(card.id)) {
        try {
          await constructorApi.deleteCard(card.id);
        } catch (e) {
          fail(e, 'Не удалось удалить карточку');
          loadAccountCards();
        }
      }
    },
    [activeCardId, isAuthenticated, fail, loadAccountCards]
  );

  /* ---------- Autosave ---------- */

  const persist = useCallback(
    async (list) => {
      if (list.length === 0) return;
      if (isAuthenticated) {
        // Карточки аккаунта: новые создаём ТОЛЬКО когда заполнены
        // name+price (иначе каждая правка на пустой карточке — 422-шум);
        // созданные — патчим целиком (partial-санитайз на бэкенде)
        await Promise.all(
          list.map(async (card) => {
            try {
              if (!Number.isInteger(card.id)) {
                if (!card.name || !card.price) return; // черновик ещё локальный
                const saved = await constructorApi.createCard(toPayload(card));
                setCards((prev) =>
                  prev.map((c) => (c.id === card.id ? { ...c, id: saved.id } : c))
                );
                setActiveCardId((prevActive) => (prevActive === card.id ? saved.id : prevActive));
              } else {
                await constructorApi.patchCard(card.id, toPayload(card));
              }
            } catch (e) {
              if (e?.status === 422) {
                notify(`Карточка «${card.name || 'без названия'}»: ${e.message}`);
              } else {
                fail(e, 'Автосохранение не удалось');
              }
            }
          })
        );
      } else if (tokenRef.current) {
        try {
          await constructorApi.saveSessionCards(tokenRef.current, list.map(toPayload));
        } catch (e) {
          if (e?.status === 410) notify('Сессия конструктора истекла — начните заново');
          else if (e?.status === 422) notify(e.message);
          else fail(e, 'Автосохранение не удалось');
        }
      }
    },
    [isAuthenticated, notify, fail]
  );

  /* Debounced autosave при изменении карточек */
  useEffect(() => {
    if (cards.length === 0) return undefined;
    clearTimeout(saveTimerRef.current);
    saveTimerRef.current = setTimeout(() => {
      persist(cardsRef.current);
    }, AUTOSAVE_DELAY_MS);
    return () => clearTimeout(saveTimerRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cards]);

  /* ---------- Валидация ---------- */

  const validateAll = useCallback(async () => {
    const list = cardsRef.current;
    if (list.length === 0 || !platformRef.current) {
      notify('Нет карточек для проверки');
      return;
    }
    setBusy(true);
    setError(null);
    try {
      let body;
      if (isAuthenticated) {
        const ids = list.map((c) => c.id).filter(Number.isInteger);
        if (ids.length === 0) {
          notify('Сначала дождитесь сохранения карточек (пару секунд)');
          setBusy(false);
          return;
        }
        body = await constructorApi.validateByIds(platformRef.current, ids);
      } else {
        body = await constructorApi.validateCards(platformRef.current, list.map(toPayload));
      }
      setValidation(body);
      const ready = body.ready || 0;
      notify(`Проверка: ${ready} из ${body.total} карточек готовы к выгрузке`);
    } catch (e) {
      fail(e, 'Валидация не удалась');
    } finally {
      setBusy(false);
    }
  }, [isAuthenticated, notify, fail]); // cards — через cardsRef (актуальный список без пересоздания колбэка)

  const issuesByCard = useMemo(() => {
    const map = new Map();
    (validation?.results || []).forEach((res) => {
      map.set(res.id ?? res.name, res.issues || []);
    });
    return map;
  }, [validation]);

  /* ---------- Claim (аноним → аккаунт) ---------- */

  const claimToAccount = useCallback(
    async (tokenOverride = null) => {
      const token = tokenOverride || tokenRef.current;
      if (!token) return false;
      setBusy(true);
      try {
        const res = await constructorApi.claimSession(token);
        try {
          sessionStorage.removeItem(CONSTRUCTOR_TOKEN_KEY);
        } catch {
          /* noop */
        }
        setSessionToken(null);
        const created = res.cards_created || 0;
        const skipped = res.cards_skipped || 0;
        notify(
          created > 0
            ? `Перенесено карточек: ${created} — смотрите «Товары» и выгружайте шаблон`
            : skipped > 0
              ? 'Карточки уже в вашем аккаунте'
              : 'В сессии не было заполненных карточек — начните новую'
        );
        await loadAccountCards();
        return true;
      } catch (e) {
        fail(e, 'Перенос карточек не удался');
        return false;
      } finally {
        setBusy(false);
      }
    },
    [notify, fail, loadAccountCards]
  );

  /* Вход/регистрация из гейта конструктора: живая анонимная сессия с
   * токеном — авто-перенос карточек в аккаунт (как claim-эффект превью,
   * Коммит 5). Идемпотентность на бэкенде: повторный claim не дублирует. */
  useEffect(() => {
    if (!isAuthenticated) return undefined;
    let token = null;
    try {
      token = sessionStorage.getItem(CONSTRUCTOR_TOKEN_KEY);
    } catch {
      token = null;
    }
    if (token) claimToAccount(token);
    return undefined;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isAuthenticated]);

  return {
    // данные
    platforms,
    limits,
    platform,
    categories,
    category,
    categorySearch,
    form,
    formLoading,
    cards,
    activeCard,
    activeCardId,
    validation,
    issuesByCard,
    busy,
    error,
    sessionToken,
    // действия
    setPlatform: (id) => {
      setPlatform(id);
      setCategory(null);
      setForm(null);
      setValidation(null);
    },
    setCategorySearch,
    selectCategory,
    setActiveCardId,
    addCard,
    updateCard,
    removeCard,
    validateAll,
    claimToAccount,
    loadAccountCards,
    clearError: () => setError(null),
  };
}

/* Пустые значения канонических полей формы (для новой карточки) */
function emptyCanonValues(fields) {
  const values = {};
  (fields || []).forEach((f) => {
    if (f.group === 'attributes') return;
    if (f.type === 'multi') values[f.code] = [];
    else if (f.type === 'boolean') values[f.code] = false;
    else values[f.code] = '';
  });
  return values;
}

/* Карточка состояния → payload API (убираем локальные/служебные ключи) */
const LOCAL_KEYS = new Set(['localKey', 'issues', 'status', 'updated_at']);

function toPayload(card) {
  const payload = {};
  Object.entries(card).forEach(([key, value]) => {
    if (!LOCAL_KEYS.has(key)) payload[key] = value;
  });
  return payload;
}
