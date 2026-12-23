import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, useLocation } from 'react-router-dom';
import React from 'react';

/* ТЗ 14.3: один раздел «Аналитика» — вкладки «Обзор»/«Качество каталога»
 * в URL (?tab=), обе смонтированы (неактивная скрыта display:none — скролл
 * сохраняется), быстрые действия навигируют, «Исправить пропуски» ведёт
 * в «Товары». */

vi.mock('../api', () => ({
  API_URL: '/api',
  api: {
    getDashboardStats: vi.fn(),
    getFillAnalytics: vi.fn(),
    getCategoryAnalytics: vi.fn(),
    getEditAnalytics: vi.fn(),
  },
}));

import { api } from '../api';
import AnalyticsPage from './AnalyticsPage';

const STATS = { total: 5, pending: 2, success: 3, error: 0, processing: 0 };

let probe = null;
const LocationProbe = () => {
  const location = useLocation();
  probe = location;
  return null;
};

const renderPage = (initialEntry = '/analytics', stats = STATS) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <LocationProbe />
        <AnalyticsPage stats={stats} />
      </MemoryRouter>
    </QueryClientProvider>
  );
};

describe('ТЗ 14.3: AnalyticsPage — вкладки', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    probe = null;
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
  });

  it('дефолт — вкладка «Обзор» без ?tab в URL; контент сводки', async () => {
    renderPage();
    expect(screen.getByRole('heading', { name: 'Аналитика' })).toBeInTheDocument();
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();
    // Счётчики статусов + лента + быстрые действия
    expect(screen.getByText('Всего товаров'.toUpperCase())).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Импорт/ })).toBeInTheDocument();

    await waitFor(() => expect(probe.search).toBe(''));
  });

  it('переключение вкладок меняет URL и контент; обе вкладки смонтированы', async () => {
    renderPage();

    fireEvent.click(screen.getByRole('tab', { name: 'Качество каталога' }));
    await waitFor(() => expect(probe.search).toBe('?tab=quality'));
    await waitFor(() => expect(screen.getByText('Заполненность полей')).toBeInTheDocument());
    expect(screen.getByText('Бренд')).toBeInTheDocument();

    // «Обзор» скрыт классом, но не размонтирован — скролл сохраняется
    expect(document.querySelector('.analytics-tab-hidden')).not.toBeNull();
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();

    // Возврат: URL чистый, контент Обзора на месте
    fireEvent.click(screen.getByRole('tab', { name: 'Обзор' }));
    await waitFor(() => expect(probe.search).toBe(''));
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();
  });

  it('unknown ?tab=... деградирует в «Обзор»', () => {
    renderPage('/analytics?tab=nonsense');
    expect(screen.getByText('Что происходит сейчас')).toBeInTheDocument();
  });

  it('быстрые действия навигируют: Импорт/Выгрузка/Конструктор', () => {
    renderPage();

    fireEvent.click(screen.getByRole('button', { name: /^Импорт$/ }));
    expect(probe.pathname).toBe('/products');
    expect(probe.search).toBe('?import=1');

    fireEvent.click(screen.getByRole('button', { name: /^Выгрузка$/ }));
    expect(probe.search).toBe('?export=1');

    fireEvent.click(screen.getByRole('button', { name: /Конструктор/ }));
    expect(probe.pathname).toBe('/constructor');
    expect(probe.search).toBe('');
  });

  it('«Исправить пропуски» ведёт в «Товары»', async () => {
    renderPage();

    fireEvent.click(screen.getByRole('tab', { name: 'Качество каталога' }));
    await waitFor(() => expect(screen.getByText('Заполненность полей')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Исправить пропуски/ }));
    expect(probe.pathname).toBe('/products');
    expect(probe.search).toBe('');
  });

  it('пустой каталог: «Обзор» — empty-state с входом в импорт-мастер', () => {
    renderPage('/analytics', { total: 0 });
    expect(screen.getByText('Статистика появится после первой операции')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Перейти к импорту' }));
    expect(probe.pathname).toBe('/products');
    expect(probe.search).toBe('?import=1');
  });
});
