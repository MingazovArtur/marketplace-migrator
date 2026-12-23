import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';

/* ТЗ 14.2: plain-копи-ассерты. Запрещённые строки (X-Request-Id, контракт-
 * тест, DRY-RUN, SKU_UPDATE, confirm_guards, ledger) не должны попадать в
 * пользовательский текст ВНЕ свёрнутого блока «Детали для поддержки».
 * Источник гейта по исходникам — tools/check-uzum-plain-copy.mjs (CI);
 * здесь — поведенческий ассерт по отрендеренному DOM. */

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

import {
  getApiKeyInfo,
  runDiagnostics,
  getShops,
  getCatalog,
} from '../../api/uzum';
import UzumApiTokenCard from './UzumApiTokenCard';
import UzumWritePanel from './UzumWritePanel';

const FORBIDDEN_RE = /X-Request-Id|DRY-RUN|контракт-тест|SKU_UPDATE|confirm_guards|\bledger\b/i;

const renderWithProviders = (ui) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>
  );
};

describe('ТЗ 14.2: plain-copy пользовательских компонентов Uzum', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getApiKeyInfo.mockResolvedValue({
      ok: true,
      data: { has_token: true, status: 'active', masked_last4: '••••1234' },
    });
    getShops.mockResolvedValue({ ok: true, data: { items: [{ id: 1, name: 'Мой магазин' }] } });
    getCatalog.mockResolvedValue({
      ok: true,
      data: {
        items: [{ sku_id: 1, sku_title: 'Тестовый товар', barcode: 'BC-1', price: 100, amount: 5 }],
      },
    });
    runDiagnostics.mockResolvedValue({
      ok: true,
      data: {
        ok: true,
        shops: [{ id: 1, name: 'Мой магазин' }],
        stocks_ok: true,
        products_ok: true,
        latency_ms: { shops: 120, stocks: 90, products: 70 },
        request_ids: ['req-111', 'req-222'],
        hints: [],
      },
    });
  });

  it('карточка подключения: проверка без технических строк, детали — в свёрнутом блоке', async () => {
    renderWithProviders(<UzumApiTokenCard onNotify={() => {}} />);

    // Ключ подключён: masked-отображение + plain-статус
    expect(await screen.findByText('••••1234')).toBeInTheDocument();
    expect(screen.getByText(/подключено/i)).toBeInTheDocument();

    // Проверка подключения (бывшая «диагностика»)
    fireEvent.click(screen.getByRole('button', { name: 'Проверить подключение' }));
    await waitFor(() =>
      expect(screen.getByText(/Проверка подключения — ключ работает/i)).toBeInTheDocument()
    );

    // X-Request-Id живёт только в свёрнутом блоке «Детали для поддержки»
    const details = document.querySelector('details.support-details');
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
    expect(details.textContent).toContain('req-111');

    // Видимый текст (без блока деталей) не содержит запрещённых строк
    const visible = document.body.textContent.replace(details.textContent, '');
    expect(visible).not.toMatch(FORBIDDEN_RE);
  });

  it('карточка «ключ без права редактирования»: plain-подсказка вместо 403', async () => {
    getApiKeyInfo.mockResolvedValue({
      ok: true,
      data: { has_token: true, status: 'edit_denied', masked_last4: '••••9999' },
    });
    renderWithProviders(<UzumApiTokenCard onNotify={() => {}} />);

    expect(
      await screen.findByText(/У ключа нет права менять цены и остатки/i)
    ).toBeInTheDocument();
    // Технический код в пользовательский текст не попадает
    expect(document.body.textContent).not.toMatch(FORBIDDEN_RE);
  });

  it('write-панель: предпросмотр и применение без технических формулировок', async () => {
    renderWithProviders(<UzumWritePanel onNotify={() => {}} />);

    // Каталог загружен: таблица выбора товаров + кнопка plain
    expect(await screen.findByText('Тестовый товар')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Предпросмотр изменений' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'История операций' })).toBeInTheDocument();
    expect(screen.queryByText(/dry-run/i)).not.toBeInTheDocument();

    // Видимый текст без запрещённых строк
    expect(document.body.textContent).not.toMatch(FORBIDDEN_RE);
  });
});
