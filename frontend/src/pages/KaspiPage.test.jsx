/* KaspiPage (Коммит 11): дымовой тест рендера и ключевых контрактов.
 *
 * Анонимный режим — SEO-CTA /app/kaspi: объяснение полосы + кнопка входа
 * (onOpenAuth). Авторизованный режим требует QueryClientProvider —
 * рендерим с провайдером и мокаем productsApi (useQuery enabled).
 * Проверяем главные контракты UI: шаги полосы, честную пометку о новых
 * карточках (кабинет, не «магия») и внешние ссылки с noopener.
 */

import { describe, it, expect, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import React from 'react';

import KaspiPage from './KaspiPage';
import { productsApi } from '../api/products';

vi.mock('../api/products', () => ({
  productsApi: {
    getProducts: vi.fn().mockResolvedValue({
      products: [{ id: 1, name: 'Смартфон тестовый', sku: 'TEST1', price: 100 }],
      total: 1,
    }),
  },
}));

function renderPage(props = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <KaspiPage {...props} />
    </QueryClientProvider>,
  );
}

describe('KaspiPage (Коммит 11: файловая полоса)', () => {
  it('анонимный режим: объяснение + кнопка входа, без таблиц товаров', () => {
    const onOpenAuth = vi.fn();
    renderPage({ isAuthenticated: false, onOpenAuth });

    expect(screen.getByText(/Kaspi\.kz: прайс-лист и привязка карточек/i)).toBeTruthy();
    const login = screen.getByRole('button', { name: /войти и собрать прайс-лист/i });
    expect(login).toBeTruthy();
    login.click();
    expect(onOpenAuth).toHaveBeenCalledTimes(1);
    // Честность: аноним видит рамку полосы, а не рабочие таблицы
    expect(screen.queryByText(/Снапшот каталога Kaspi/i)).toBeNull();
  });

  it('авторизованный режим: три шага полосы и честная пометка про кабинет', () => {
    renderPage({ isAuthenticated: true, onNotify: vi.fn() });

    expect(screen.getByText(/1\. Снапшот каталога Kaspi/i)).toBeTruthy();
    expect(screen.getByText(/2\. Товары и привязка к карточкам/i)).toBeTruthy();
    expect(screen.getByText(/3\. Прайс-лист/i)).toBeTruthy();
    // новые карточки — в кабинете, API-контур честно назван «в разработке»
    expect(screen.getByText(/Новые карточки создаются в кабинете/i)).toBeTruthy();
  });

  it('ссылка на гайд Kaspi — внешняя и с noopener', () => {
    renderPage({ isAuthenticated: true, onNotify: vi.fn() });
    const link = screen.getByText(/Гайд Kaspi для партнёров/i);
    expect(link.getAttribute('href')).toBe('https://guide.kaspi.kz/partner/ru/shop/api/goods');
    expect(link.getAttribute('rel')).toBe('noopener noreferrer');
    expect(link.getAttribute('target')).toBe('_blank');
  });

  it('авторизованный режим: товар загружен, кнопка матчинга без выбора неактивна', async () => {
    renderPage({ isAuthenticated: true, onNotify: vi.fn() });

    // товар пришёл из useQuery — кнопки появились
    const matchBtn = await screen.findByRole('button', { name: /проверить совпадения/i });
    expect(matchBtn.disabled).toBe(true); // ничего не выбрано
    expect(screen.getByText(/Смартфон тестовый/i)).toBeTruthy();
    expect(productsApi.getProducts).toHaveBeenCalled();
  });
});
