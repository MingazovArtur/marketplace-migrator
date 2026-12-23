import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';
import App from './App';

/* Smoke-тест App: связка «роутер + кэш + layout». Мокаем агрегатор api —
 * из сетевых вызовов при маунте нужны только getMe/getStats/getProducts/
 * getGaps/getSpecNames/getEditHistory, остальные сработают по кликам.
 * Коммит 5: claimPreview/sendEvent — перенос товаров из публичного демо. */
vi.mock('./api', () => ({
  API_URL: '/api',
  api: {
    getMe: vi.fn(),
    getStats: vi.fn(),
    getProducts: vi.fn(),
    getGaps: vi.fn(),
    getSpecNames: vi.fn(),
    getEditHistory: vi.fn(),
    claimPreview: vi.fn(),
    demoLogin: vi.fn(),
    sendEvent: vi.fn(),
    getAdminFunnel: vi.fn(),
    exportPreview: vi.fn(),
    validateExport: vi.fn(),
    getCategoryCounts: vi.fn(),
    listOzonTemplates: vi.fn(),
    exportTemplate: vi.fn(),
    getDashboardStats: vi.fn(),
    getFillAnalytics: vi.fn(),
    getCategoryAnalytics: vi.fn(),
    getEditAnalytics: vi.fn(),
    importProducts: vi.fn(),
    importFromFile: vi.fn(),
    previewFileImport: vi.fn(),
    downloadImportTemplate: vi.fn(),
  },
}));

/* ТЗ 14.2: контур Uzum — фейковый модуль (без сети) для встроенных блоков */
vi.mock('./api/uzum', () => ({
  getApiKeyInfo: vi.fn(),
  saveApiKey: vi.fn(),
  revokeApiKey: vi.fn(),
  runDiagnostics: vi.fn(),
  getShops: vi.fn(),
  getCatalog: vi.fn(),
  writePreview: vi.fn(),
  writeCommit: vi.fn(),
  writeJob: vi.fn(),
  writeRetry: vi.fn(),
  writeRollback: vi.fn(),
  writeOps: vi.fn(),
  buildFeedbackTicket: vi.fn(() => 'текст тикета для поддержки'),
  adminUzumSummary: vi.fn(),
  adminUzumKillSwitch: vi.fn(),
}));

import { api } from './api';
import { getApiKeyInfo, saveApiKey } from './api/uzum';

const USER = { id: 7, email: 'user@example.com', role: 'user' };
const STATS = { total: 1, pending: 1, success: 0, error: 0, processing: 0 };
const LIST = {
  products: [{ id: 1, title: 'Тестовый товар', status: 'pending', price: 100, photos: [] }],
  total: 1,
};

const renderApp = (initialEntry = '/') => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>
  );
};

describe('App (smoke: маршруты + TanStack Query)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    // Тур обучения не запускаем — он накрывает интерфейс оверлеем
    localStorage.setItem('onboarding_tour_v2', 'true');
    api.getMe.mockResolvedValue(USER);
    api.getStats.mockResolvedValue(STATS);
    api.getProducts.mockResolvedValue(LIST);
    api.getGaps.mockResolvedValue({ gaps: {} });
    api.getSpecNames.mockResolvedValue([]);
    api.getEditHistory.mockResolvedValue({ has_undo: false });
    // ТЗ 14.2: выгрузка — benign-моки превью файловой полосы
    api.exportPreview.mockResolvedValue({ total: 1, product_ids: [1] });
    api.validateExport.mockResolvedValue(null);
    api.getCategoryCounts.mockResolvedValue({});
    api.listOzonTemplates.mockResolvedValue({ templates: [] });
    api.exportTemplate.mockResolvedValue({});
    // ТЗ 14.3: аналитика — Обзор (StatsDashboard) + Качество каталога
    api.getDashboardStats.mockResolvedValue({
      period_days: 7,
      totals: { operations: 3, success: 2, error: 1 },
      success_rate: 67,
      avg_duration_ms: 1500,
      by_day: [],
      by_operation: [],
      by_platform: [],
    });
    api.getFillAnalytics.mockResolvedValue({
      total: 5,
      ready_pct: 80,
      ready_count: 4,
      avg_fill_pct: 70,
      fields: [{ key: 'brand', label: 'Бренд', pct: 60, critical: true }],
    });
    api.getCategoryAnalytics.mockResolvedValue({ categories: [] });
    api.getEditAnalytics.mockResolvedValue({ total: 0, by_day: [], recent: [], by_action: [] });
    // ТЗ 14.4: мастер импорта — benign-моки
    api.importProducts.mockResolvedValue({ success: true, imported: 5 });
    api.importFromFile.mockResolvedValue({ success: true, imported: 5 });
    api.previewFileImport.mockResolvedValue({ success: true, preview: null });
    api.downloadImportTemplate.mockResolvedValue({});
    getApiKeyInfo.mockResolvedValue({ ok: true, data: { has_token: false } });
  });

  it('гость видит публичный лендинг, рабочие маршруты не рендерятся', async () => {
    api.getMe.mockRejectedValue(new Error('Не авторизован (HTTP 401)'));
    renderApp();

    await waitFor(() => expect(api.getMe).toHaveBeenCalled());
    await waitFor(() => {
      expect(document.querySelector('.public-layout')).toBeInTheDocument();
    });
    // Список товаров не грузится — рабочий layout не смонтирован
    expect(api.getProducts).not.toHaveBeenCalled();
    expect(document.querySelector('.app-layout')).not.toBeInTheDocument();
  });

  it('залогиненный: «/» редиректит в последнюю вкладку (по умолчанию /products)', async () => {
    renderApp('/');

    // Дефолтный вид — «Товары»: страница запросила список
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );
    expect(api.getProducts).toHaveBeenCalled();
    expect(screen.getByRole('link', { name: /Аналитика/ })).toBeInTheDocument();
    // ТЗ 14.3: «Дашборд» из дерева удалён
    expect(screen.queryByRole('link', { name: /Дашборд/ })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Товары/ })).toBeInTheDocument();
  });

  it('навигация по сайдбару переключает маршруты без перезагрузки', async () => {
    renderApp('/');

    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );

    // ТЗ 14.3: один раздел «Аналитика», вкладка «Обзор»
    fireEvent.click(screen.getByRole('link', { name: /Аналитика/ }));
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Аналитика' })).toBeInTheDocument()
    );
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();
  });

  /* ==================== ТЗ 14.3: Аналитика = Дашборд + Аналитика ==================== */

  it('закладка /dashboard попадает в Обзор; вкладки и быстрые действия работают', async () => {
    renderApp('/dashboard');

    // Редирект в единственный раздел «Аналитика», вкладка «Обзор»
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Аналитика' })).toBeInTheDocument()
    );
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();

    // Переключение на «Качество каталога» без перезагрузки
    fireEvent.click(screen.getByRole('tab', { name: 'Качество каталога' }));
    await waitFor(() =>
      expect(screen.getByText('Заполненность полей')).toBeInTheDocument()
    );
    // «Обзор» скрыт, но смонтирован (скролл сохраняется при возврате)
    expect(document.querySelector('.analytics-tab-hidden')).not.toBeNull();

    // Возврат в Обзор — контент на месте
    fireEvent.click(screen.getByRole('tab', { name: 'Обзор' }));
    await waitFor(() =>
      expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument()
    );

    // Быстрые действия: «Выгрузка» открывает модалку поверх списка товаров
    fireEvent.click(screen.getByRole('button', { name: /Выгрузка/ }));
    await waitFor(() =>
      expect(screen.getByText('Выгрузка для площадки')).toBeInTheDocument()
    );
    expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument();
  });

  it('админский маршрут /specs-monitor обычному пользователю недоступен', async () => {
    renderApp('/specs-monitor');

    // Не админ → тихий редирект на «Товары»
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );
  });

  /* ==================== Баг 1: кнопка «Помощь» у профиля ==================== */

  it('баг 1: «Помощь» в рабочем режиме открывает справку, а не /products', async () => {
    renderApp('/');

    // Ждём рабочий layout (редирект «/» → последняя вкладка → «Товары»)
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );

    // Клик по кнопке «Помощь» рядом с профилем
    fireEvent.click(screen.getByRole('link', { name: /Помощь/ }));
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Как это работает' })).toBeInTheDocument()
    );
    // Мы на /help, а не на /products: заголовок «Товары» исчез
    expect(screen.queryByRole('heading', { name: 'Товары' })).not.toBeInTheDocument();
  });

  /* ==================== ТЗ 14.2: Uzum как обычная площадка ==================== */

  it('меню не содержит «Uzum API», старый роут ведёт в единый флоу выгрузки', async () => {
    renderApp('/uzum-api');

    // Редирект /uzum-api → /products?target=uzum → модалка с предвыбранным Uzum
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );
    await waitFor(() =>
      expect(screen.getByText('Файл для кабинета')).toBeInTheDocument()
    );
    expect(screen.getByText('Обновить цены и остатки по API')).toBeInTheDocument();
    // Пункт «Uzum API» из дерева удалён
    expect(screen.queryByRole('link', { name: /Uzum API/ })).not.toBeInTheDocument();
    // Чип «бета» — ровно один, у API-режима (не на всю страницу)
    expect(document.querySelectorAll('.beta-chip')).toHaveLength(1);
  });

  it('inline-подключение ключа работает в модалке без ухода со страницы', async () => {
    renderApp('/uzum-api');

    await waitFor(() =>
      expect(screen.getByText('Обновить цены и остатки по API')).toBeInTheDocument()
    );
    fireEvent.click(screen.getByRole('button', { name: /Обновить цены и остатки по API/ }));

    // Карточка подключения — внутри модалки (без навигации на другую страницу)
    const input = screen.getByPlaceholderText('Ключ из кабинета Uzum');
    expect(input).toBeInTheDocument();
    fireEvent.change(input, { target: { value: 'uzum-key-42' } });

    saveApiKey.mockResolvedValueOnce({
      ok: true,
      data: { masked_last4: '••••1234', shops: [{ id: 5, name: 'Мой магазин' }] },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Подключить' }));

    await waitFor(() =>
      expect(screen.getByText(/Ключ подключён \(••••1234\) — магазин: Мой магазин/)).toBeInTheDocument()
    );
    // Мы всё ещё на /products с открытой модалкой — навигации не было
    expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument();
  });

  /* ==================== ТЗ 14.4: импорт — мастер в «Товарах» ==================== */

  it('меню без «Импорт»; закладка /import открывает мастер поверх «Товаров»', async () => {
    renderApp('/import');

    await waitFor(() => expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Импорт товаров' })).toBeInTheDocument()
    );
    expect(screen.getByText('Загрузка карточек из файлов или по API')).toBeInTheDocument();
    // Вкладки мастера
    expect(screen.getByRole('tab', { name: /Файл Excel\/CSV/ })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'API-ключ' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'YML-фид' })).toBeInTheDocument();
    // Пункт «Импорт» из дерева удалён
    expect(screen.queryByRole('link', { name: /^Импорт$/ })).not.toBeInTheDocument();
  });

  it('empty-state каталога: «Импортировать каталог» + «Собрать карточку вручную»', async () => {
    // Мастер первой миграции не должен накрывать empty-state автопоказом
    localStorage.setItem('first_migration_wizard_v1', 'true');
    api.getProducts.mockResolvedValue({ products: [], total: 0 });
    api.getStats.mockResolvedValue({ total: 0, pending: 0, success: 0, error: 0, processing: 0 });

    renderApp('/');
    await waitFor(() => expect(screen.getByText('Пока нет товаров')).toBeInTheDocument());

    // Вторая CTA ведёт в конструктор (новая, вместо «Мастер первой миграции»)
    fireEvent.click(screen.getByRole('button', { name: /Собрать карточку вручную/ }));
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Конструктор карточки товара' })).toBeInTheDocument()
    );
  });

  it('после импорта с незавершённым маппингом — CTA «Перейти в Маппинг»', async () => {
    api.getCategoryAnalytics.mockResolvedValue({
      categories: [{ category: 'Одежда', mapped_pct: 0 }],
    });

    renderApp('/');
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: 'Товары' })).toBeInTheDocument()
    );

    // Мастер из кнопки «Импорт» в шапке «Товаров» — вкладка API-ключ
    fireEvent.click(screen.getByRole('button', { name: /^Импорт$/ }));
    await waitFor(() => expect(screen.getByRole('tab', { name: 'API-ключ' })).toBeInTheDocument());
    fireEvent.click(screen.getByRole('tab', { name: 'API-ключ' }));

    fireEvent.change(screen.getByPlaceholderText('test:test'), {
      target: { value: 'ozon:key-1' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Импортировать' }));

    // Тост + переход в список + CTA маппинга
    await waitFor(() =>
      expect(screen.getByText(/Импортировано 5 товаров/)).toBeInTheDocument()
    );
    await waitFor(() => expect(screen.getByText('Перейти в Маппинг →')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Перейти в Маппинг/ }));
    await waitFor(() =>
      expect(screen.getByText('Настройка маппинга категорий')).toBeInTheDocument()
    );
    expect(screen.queryByText('Перейти в Маппинг →')).not.toBeInTheDocument();
  });

  /* ==================== Коммит 4/5: публичное демо и claim ==================== */

  it('гость на /demo видит страницу демо (S0), /preview редиректит туда же', async () => {
    api.getMe.mockRejectedValue(new Error('Не авторизован (HTTP 401)'));
    renderApp('/demo');

    await waitFor(() => {
      expect(screen.getByText(/Демо: перенесите свои товары/i)).toBeInTheDocument();
    });
  });

  it('claim-эффект: после входа с токеном демо переносит товары и чистит sessionStorage', async () => {
    sessionStorage.setItem('mm_pub_token', 'tok-42');
    api.claimPreview.mockResolvedValue({ products_created: 5, products_updated: 2 });

    renderApp('/');
    // authChecked → isAuthenticated → эффект запускает claim
    await waitFor(() => expect(api.claimPreview).toHaveBeenCalledWith('tok-42'));
    await waitFor(() =>
      expect(screen.getByText(/Перенесено 5 товаров \(2 обновлено\)/)).toBeInTheDocument()
    );
    expect(sessionStorage.getItem('mm_pub_token')).toBeNull();
    // beacon регистрации из публичного гейта
    expect(api.sendEvent).toHaveBeenCalledWith('register_from_public', { token: 'tok-42' });
  });

  it('claim 410: тост «Сессия демо истекла» и возврат на /demo', async () => {
    sessionStorage.setItem('mm_pub_token', 'tok-dead');
    const e = new Error('Сессия демо истекла (HTTP 410)');
    e.status = 410;
    api.claimPreview.mockRejectedValue(e);

    renderApp('/');
    await waitFor(() => expect(api.claimPreview).toHaveBeenCalledWith('tok-dead'));
    await waitFor(() =>
      expect(screen.getByText(/Сессия демо истекла/)).toBeInTheDocument()
    );
    expect(sessionStorage.getItem('mm_pub_token')).toBeNull();
  });

  it('claim 503: один ретрай, затем тост-ошибка', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    sessionStorage.setItem('mm_pub_token', 'tok-503');
    const e = new Error('Хранилище недоступно (HTTP 503)');
    e.status = 503;
    api.claimPreview.mockRejectedValueOnce(e).mockRejectedValueOnce(e);

    renderApp('/');
    await waitFor(() => expect(api.claimPreview).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(api.claimPreview).toHaveBeenCalledTimes(2)); // ретрай
    await waitFor(() =>
      expect(screen.getByText(/Не удалось перенести товары из демо/)).toBeInTheDocument()
    );
    vi.useRealTimers();
  });
});
