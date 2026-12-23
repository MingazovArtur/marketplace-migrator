import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import React from 'react';

/* ТЗ 14.4: мастер импорта — вкладки Файл/API-ключ/YML-фид, фокус-трап,
 * Esc с подтверждением при незакоммиченном превью, prod/dev-подсказки
 * (test-ключи — только dev). */

vi.mock('../../api', () => ({
  API_URL: '/api',
  api: {
    importProducts: vi.fn(),
    importFromFile: vi.fn(),
    previewFileImport: vi.fn(),
    downloadImportTemplate: vi.fn(),
  },
}));

import { api } from '../../api';
import { prodHint, keyPlaceholder, ymlPlaceholder, PROD_KEY_HINT } from '../../utils/importHints';
import ImportModal from './ImportModal';

const renderModal = (props = {}) => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ImportModal isOpen onClose={vi.fn()} onImport={vi.fn()} onFileImport={vi.fn()} {...props} />
      </MemoryRouter>
    </QueryClientProvider>
  );
};

describe('ТЗ 14.4: ImportModal — мастер импорта', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.previewFileImport.mockResolvedValue({
      success: true,
      preview: {
        total_estimated: 10,
        valid_estimated: 8,
        errors: [],
        columns: ['Название', 'Цена'],
        preview: [{ Название: 'Товар', Цена: 100 }],
        warnings: [],
      },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('заголовок/подзаголовок и три вкладки; «Файл» — рекомендуемый, дефолт', () => {
    renderModal();
    expect(screen.getByRole('heading', { name: 'Импорт товаров' })).toBeInTheDocument();
    expect(screen.getByText('Загрузка карточек из файлов или по API')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: /Файл Excel\/CSV/ })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tab', { name: 'API-ключ' })).toBeInTheDocument();
    // ozon: api-метод есть, YML — нет (вкладка отключена)
    expect(screen.getByRole('tab', { name: 'API-ключ' }).disabled).toBe(false);
    expect(screen.getByRole('tab', { name: 'YML-фид' }).disabled).toBe(true);
    // Файловая зона видна сразу
    expect(screen.getByText(/Перетащите файл сюда/)).toBeInTheDocument();
  });

  it('для файловой площадки (Магнит) вкладки API/YML отключены с подсказкой', () => {
    renderModal();
    fireEvent.click(screen.getByRole('button', { name: /Магнит Маркет/ }));
    expect(screen.getByRole('tab', { name: 'API-ключ' }).disabled).toBe(true);
    expect(screen.getByRole('tab', { name: 'YML-фид' }).disabled).toBe(true);
    expect(screen.getByRole('tab', { name: /Файл Excel\/CSV/ })).toHaveAttribute('aria-selected', 'true');
  });

  it('вкладка API-ключ: ввод ключа уходит в onImport с префиксом площадки', () => {
    const onImport = vi.fn();
    renderModal({ onImport });
    fireEvent.click(screen.getByRole('tab', { name: 'API-ключ' }));
    fireEvent.change(screen.getByPlaceholderText(keyPlaceholder()), {
      target: { value: 'my-secret-key' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Импортировать' }));
    expect(onImport).toHaveBeenCalledWith('ozon:my-secret-key');
  });

  it('вкладка YML-фид: требует https-ссылку (ozon → yml недоступен)', () => {
    renderModal();
    // ozon не YML-способен — вкладка YML отключена; яндекс — способна
    fireEvent.click(screen.getByRole('button', { name: /Яндекс Маркет/ }));
    const ymlTab = screen.getByRole('tab', { name: 'YML-фид' });
    expect(ymlTab.disabled).toBe(false);

    fireEvent.click(ymlTab);
    fireEvent.change(screen.getByPlaceholderText(ymlPlaceholder()), {
      target: { value: 'не-ссылка' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Импортировать' }));
    expect(screen.getByText('Нужна ссылка на YML-фид (https://…)')).toBeInTheDocument();
  });

  it('Esc при незакоммиченном превью — с подтверждением; отказ не закрывает', async () => {
    const confirmSpy = vi.spyOn(window, 'confirm');
    const onClose = vi.fn();
    renderModal({ onClose });

    // Выбираем файл → превью (незакоммиченное)
    const input = document.querySelector('input[type="file"]');
    fireEvent.change(input, { target: { files: [new File(['x'], 'catalog.xlsx')] } });
    await waitFor(() => expect(screen.getByText('Строк в файле:')).toBeInTheDocument());

    const modal = document.querySelector('.modal');
    confirmSpy.mockReturnValue(false);
    fireEvent.keyDown(modal, { key: 'Escape' });
    expect(confirmSpy).toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    confirmSpy.mockReturnValue(true);
    fireEvent.keyDown(modal, { key: 'Escape' });
    expect(onClose).toHaveBeenCalled();
  });

  it('фокус-трап: при открытии фокус внутри модалки', () => {
    renderModal();
    const modal = document.querySelector('.modal');
    expect(modal).not.toBeNull();
    expect(modal.contains(document.activeElement)).toBe(true);
  });

  it('prod-подсказки: тестовые значения вычищаются (ТЗ 14.4)', () => {
    expect(prodHint('Тест: test:test · Реальный API: CLIENT_ID:API_KEY', false)).toBe(
      'Реальный API: CLIENT_ID:API_KEY',
    );
    expect(prodHint('Тест: mock_wb_key (демо-режим) · Реальный API: API-ключ Wildberries', false)).toBe(
      'Реальный API: API-ключ Wildberries',
    );
    expect(prodHint('Тест: mock_wb_key (демо-режим)', false)).toBe(PROD_KEY_HINT);
    expect(prodHint('Тест: test:test · Реальный API: CLIENT_ID:API_KEY', true)).toBe(
      'Тест: test:test · Реальный API: CLIENT_ID:API_KEY',
    );
    expect(keyPlaceholder(false)).toBe('Ключ площадки');
    expect(ymlPlaceholder(false)).toBe('https://.../yml.xml');
  });
});
