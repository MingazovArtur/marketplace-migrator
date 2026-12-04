import { useCallback, useEffect, useRef, useState } from 'react';
import { publicApi, PublicApiError } from '../api/public';

/**
 * usePublicPreview — машина состояний анонимного демо своего файла
 * (Коммит 4 «frontend flow S0–S3»).
 *
 * Состояния:
 *   S0 upload     — UploadZone (drag-drop, предпроверки, sample, конфиг)
 *   S1 parsing    — «Разбираем файл…» + таблица кодов ошибок
 *   S2 value      — ValueScreen (сводка, issues, цель, before/after, правила)
 *   S2m mapping   — ColumnMapper (unknown-шаблон; payload.unknown_template)
 *   S3 gate       — GateModal поверх S2 («Создать аккаунт и скачать»)
 *
 * Token живёт в sessionStorage (mm_pub_token): восстановление S2 после
 * регистрации (Коммит 5: claim-эффект в App.jsx), 410 SESSION_EXPIRED —
 * очистка и возврат в S0. В URL токен не кладём — ссылками не делимся.
 *
 * Beacon: preview_view шлём РОВНО один раз на просмотр (ref-guard),
 * gate_click — при открытии гейта. Падения молча (sendEvent сам глотает).
 */

export const TOKEN_STORAGE_KEY = 'mm_pub_token';

/* Человекочитаемые тексты ошибок S1 (код → текст + что делать).
 * Фолбэк — сообщение бэкенда (оно уже человеческое). */
const ERROR_TEXTS = {
  FILE_TOO_LARGE: (cfg) =>
    `Файл больше ${cfg?.limits?.max_file_size_mb ?? 5} МБ. Скачайте пример — он заведомо проходит по лимиту.`,
  TOO_MANY_ROWS: (cfg) =>
    `В демо не больше ${cfg?.limits?.max_rows ?? 50} строк. Загрузите полный файл после регистрации — ограничений нет.`,
  UNSUPPORTED_FORMAT: () =>
    'Поддерживаются только файлы .xlsx и .csv — как в выгрузке из кабинета площадки.',
  RATE_LIMITED: (cfg, err) =>
    err?.retryAfter
      ? `Слишком много загрузок. Повторите через ${Math.ceil(err.retryAfter / 60)} мин.`
      : 'Слишком много загрузок — немного подождите и попробуйте снова.',
  SESSION_EXPIRED: () => 'Демо-сессия истекла (24 часа). Загрузите файл заново.',
  PUBLIC_STORE_UNAVAILABLE: () => 'Хранилище демо временно недоступно. Попробуйте ещё раз через минуту.',
  PUBLIC_DISABLED: () => 'Демо временно отключено. Попробуйте позже или создайте аккаунт.',
};

export function usePublicPreview() {
  /* stage: 'upload' | 'parsing' | 'value' | 'mapping' */
  const [stage, setStage] = useState('upload');
  const [config, setConfig] = useState(null);
  const [token, setToken] = useState(null);
  const [payload, setPayload] = useState(null);
  const [error, setError] = useState(null); // {code, message, retryAfter, fatal}
  const [busy, setBusy] = useState(false); // target/columns в полёте

  const viewedTokenRef = useRef(null); // preview_view — ровно один раз
  const tokenRef = useRef(null); // актуальный токен для beacon-замыканий

  /* ---------- Конфиг (S0): лимиты, площадки, гейт ---------- */
  useEffect(() => {
    let cancelled = false;
    publicApi
      .getConfig()
      .then((cfg) => {
        if (!cancelled) setConfig(cfg);
      })
      .catch(() => {
        /* конфиг не критичен: S0 работает на дефолтах, ошибки покажет загрузка */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  /* ---------- Beacon: события уходят с актуальным токеном (ref, не state —
   * замыкание внутри upload ещё не видит новый state) ---------- */
  const emitBeacon = useCallback((event, props = {}) => {
    const tok = tokenRef.current;
    if (event === 'preview_view' && viewedTokenRef.current === tok) return; // дубль
    if (event === 'preview_view') viewedTokenRef.current = tok;
    publicApi.sendEvent(event, { token: tok, props });
  }, []);

  /* ---------- Ошибки: код + текст + стратегия (S0-сброс или ретрай) ---------- */
  const makeError = useCallback(
    (err) => {
      if (err instanceof PublicApiError) {
        const text = ERROR_TEXTS[err.code]?.(config, err) || err.message;
        return {
          code: err.code || 'UNKNOWN',
          message: text,
          retryAfter: err.retryAfter,
          /* SESSION_EXPIRED — сброс в S0; STORE_UNAVAILABLE — кнопка «Повторить»;
           * остальное — тоже S0 (пользователь меняет файл) */
          fatal: err.code !== 'PUBLIC_STORE_UNAVAILABLE',
        };
      }
      return { code: 'UNKNOWN', message: err?.message || 'Неизвестная ошибка', retryAfter: null, fatal: true };
    },
    [config],
  );

  /* ---------- S0 → S1 → S2: загрузка файла ---------- */
  const upload = useCallback(
    async (file, target) => {
      setError(null);
      setStage('parsing');
      try {
        const data = await publicApi.uploadPreview(file, target);
        setToken(data.token);
        tokenRef.current = data.token;
        try {
          sessionStorage.setItem(TOKEN_STORAGE_KEY, data.token);
        } catch {
          /* приватный режим Safari — живём без resume */
        }
        const pl = data.payload;
        setPayload(pl);
        /* unknown-шаблон — не ошибка (ТЗ п.6): сразу мастер маппинга */
        setStage(pl?.unknown_template ? 'mapping' : 'value');
        if (!pl?.unknown_template) emitBeacon('preview_view', { target: pl?.target_platform });
        return true;
      } catch (e) {
        const err = makeError(e);
        setError(err);
        /* 429/503 не сбрасываем в S0 молча — текст остаётся на S1-экране
         * с кнопкой «Повторить»/«Назад»; юзер решает */
        setStage(err.fatal ? 'upload' : 'parsing');
        return false;
      }
    },
    [emitBeacon, makeError],
  );

  /* ---------- S2m → S2: маппинг колонок ---------- */
  const applyColumnMap = useCallback(
    async (columnMap) => {
      if (!token) return false;
      setBusy(true);
      setError(null);
      try {
        const data = await publicApi.applyColumns(token, columnMap);
        setPayload(data.payload);
        setStage('value');
        emitBeacon('preview_view', { target: data.payload?.target_platform });
        return true;
      } catch (e) {
        setError(makeError(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [emitBeacon, makeError, token],
  );

  /* ---------- Смена цели (S2): пересчёт сводки ---------- */
  const changeTarget = useCallback(
    async (target) => {
      if (!token) return false;
      setBusy(true);
      setError(null);
      try {
        const data = await publicApi.changeTarget(token, target);
        setPayload(data.payload);
        return true;
      } catch (e) {
        setError(makeError(e));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [makeError, token],
  );

  /* ---------- Resume: mount /demo с сохранённым token → GET preview ---------- */
  const resume = useCallback(async () => {
    let saved = null;
    try {
      saved = sessionStorage.getItem(TOKEN_STORAGE_KEY);
    } catch {
      saved = null;
    }
    if (!saved) return false;
    setBusy(true);
    try {
      const data = await publicApi.getPreview(saved);
      setToken(data.token);
      tokenRef.current = data.token;
      setPayload(data.payload);
      setStage(data.payload?.unknown_template ? 'mapping' : 'value');
      return true;
    } catch (e) {
      const err = makeError(e); // 410 SESSION_EXPIRED → чистим
      try {
        sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      } catch {
        /* noop */
      }
      setError(err.code === 'SESSION_EXPIRED' ? null : err);
      setStage('upload');
      return false;
    } finally {
      setBusy(false);
    }
  }, [makeError]);

  /* ---------- Полный сброс (кнопка «Загрузить другой файл») ---------- */
  const reset = useCallback(() => {
    try {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch {
      /* noop */
    }
    viewedTokenRef.current = null;
    tokenRef.current = null;
    setToken(null);
    setPayload(null);
    setError(null);
    setStage('upload');
  }, []);

  /* ---------- S3: гейт ---------- */
  const [gateOpen, setGateOpen] = useState(false);
  const openGate = useCallback(() => {
    setGateOpen(true);
    emitBeacon('gate_click');
  }, [emitBeacon]);

  return {
    stage,
    config,
    token,
    payload,
    error,
    busy,
    gateOpen,
    actions: {
      upload,
      applyColumnMap,
      changeTarget,
      resume,
      reset,
      openGate,
      closeGate: () => setGateOpen(false),
      clearError: () => setError(null),
      emitBeacon,
    },
  };
}
