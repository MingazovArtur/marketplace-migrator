import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';

/* ТЗ 14.2: ExportModal — Uzum показывает два режима (файл | API),
 * чип «бета» только у API-режима, inline-подключение работает без
 * навигации, в API-режиме файловая полоса скрыта. */

vi.mock('../../api', () => ({
  API_URL: '/api',
  api: {
    exportPreview: vi.fn(),
    validateExport: vi.fn(),
    getCategoryCounts: vi.fn(),
    listOzonTemplates: vi.fn(),
    exportTemplate: vi.fn(),
    applyDefaults: vi.fn(),
  },
}));

vi.mock('../../api/uzum', () => ({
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

import { api } from '../../api';
import { getApiKeyInfo, getShops, getCatalog, writePreview, saveApiKey } from '../../api/uzum';
import ExportModal from './ExportModal';

const renderModal = (props = {}) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ExportModal
          isOpen
          onClose={() => {}}
          onExport={() => {}}
          initialPlatform="uzum"
          onNotify={() => {}}
          {...props}
        />
      </MemoryRouter>
    </QueryClientProvider>
  );
};

describe('ТЗ 14.2: ExportModal — Uzum, два режима', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.exportPreview.mockResolvedValue({ total: 1, product_ids: [1] });
    api.validateExport.mockResolvedValue(null);
    api.getCategoryCounts.mockResolvedValue({});
    api.listOzonTemplates.mockResolvedValue({ templates: [] });
    getApiKeyInfo.mockResolvedValue({ ok: true, data: { has_token: false } });
    getShops.mockResolvedValue({ ok: true, data: { items: [{ id: 1, name: 'Мой магазин' }] } });
    getCatalog.mockResolvedValue({
      ok: true,
      data: {
        items: [
          { sku_id: 1, sku_title: 'Тестовый товар', barcode: 'BC-1', price: 100, amount: 5 },
        ],
      },
    });
  });

  it('дефолт — файловый режим; переключатель содержит оба режима и один чип «бета»', async () => {
    renderModal();

    expect(await screen.findByText('Файл для кабинета')).toBeInTheDocument();
    expect(screen.getByText('Обновить цены и остатки по API')).toBeInTheDocument();
    // Чип «бета» — ровно один и только у API-режима
    expect(document.querySelectorAll('.beta-chip')).toHaveLength(1);
    // Дефолт — файл: превью файловой полосы грузится
    await waitFor(() => expect(api.exportPreview).toHaveBeenCalled());
  });

  it('без ключа в API-режиме — inline-подключение внутри модалки, файловая полоса скрыта', async () => {
    renderModal();

    await waitFor(() => expect(screen.getByText('Файл для кабинета')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Обновить цены и остатки по API/ }));

    // Inline-карточка подключения — прямо в модалке, без ухода на другую страницу
    expect(screen.getByText('Ключ создаётся в кабинете Uzum: Настройки → Ключи API. Выберите доступ на редактирование цен и остатков.', { exact: false })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Ключ из кабинета Uzum')).toBeInTheDocument();

    // Файловая полоса в API-режиме скрыта
    expect(screen.queryByLabelText('Статус товаров:')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Шаблон/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Скачать файл/ })).not.toBeInTheDocument();

    // Превью файловой полосы не перезагружается в API-режиме
    const calls = api.exportPreview.mock.calls.length;
    await new Promise((r) => setTimeout(r, 50));
    expect(api.exportPreview.mock.calls.length).toBe(calls);
  });

  it('с подключённым ключом в API-режиме — встроенная write-панель (предпросмотр → применение)', async () => {
    getApiKeyInfo.mockResolvedValue({
      ok: true,
      data: { has_token: true, status: 'active', masked_last4: '••••1234' },
    });
    renderModal();

    await waitFor(() => expect(screen.getByText('Файл для кабинета')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Обновить цены и остатки по API/ }));

    await waitFor(() => expect(screen.getByText('Цены и остатки через API')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: 'Предпросмотр изменений' })).toBeInTheDocument();

    // Полный флоу: выбор товара → новое значение → предпросмотр → применение
    await waitFor(() => expect(screen.getByText('Тестовый товар')).toBeInTheDocument());
    fireEvent.click(screen.getAllByRole('checkbox')[0]);
    fireEvent.change(screen.getAllByRole('spinbutton')[0], { target: { value: '90' } });

    writePreview.mockResolvedValue({
      ok: true,
      data: {
        job_id: 'job-1',
        kind: 'apply',
        status: 'preview',
        consent_required: false,
        rows: [{ field: 'price', sku_id: 1, old_value: 100, new_value: 90, guards: [] }],
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Предпросмотр изменений' }));

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Применить изменения' })).toBeInTheDocument()
    );
    // Таблица «было → станет» видна
    expect(screen.getByText('Станет')).toBeInTheDocument();
  });

  it('ошибка подключения ключа — человеческим языком, детали свёрнуты', async () => {
    const onNotify = vi.fn();
    renderModal({ onNotify });

    await waitFor(() => expect(screen.getByText('Файл для кабинета')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /Обновить цены и остатки по API/ }));

    const input = screen.getByPlaceholderText('Ключ из кабинета Uzum');
    fireEvent.change(input, { target: { value: 'broken-key' } });

    saveApiKey.mockResolvedValue({
      ok: false,
      status: 403,
      error: 'Что-то пошло не так',
      data: { error: { code: 'UZUM_EDIT_DENIED', message: 'edit denied' } },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Подключить' }));

    // Сообщение — человеческим языком (без кодов), уходит в onNotify
    await waitFor(() =>
      expect(onNotify).toHaveBeenCalledWith(
        expect.stringMatching(/У ключа нет права менять цены и остатки/i),
      )
    );
    // Технические детали — в свёрнутом блоке, не в основном тексте
    const details = document.querySelector('details.support-details');
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
  });
});
