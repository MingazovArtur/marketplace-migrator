import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import React from 'react';
import TemplatesPage from './TemplatesPage';

/* R58: контракт api + сценарии личных шаблонов.
 *
 * Мок повторяет РЕАЛЬНЫЙ состав api/exports.js: если страница позовёт
 * метод, которого нет, — TypeError и тест падает (как в AdminPage.test). */
vi.mock('../api', () => ({
  api: {
    // Общие эталоны
    listOzonTemplatesMeta: vi.fn(),
    getSpecNames: vi.fn(),
    uploadOzonTemplate: vi.fn(),
    downloadOzonTemplate: vi.fn(),
    deleteOzonTemplate: vi.fn(),
    // Личные шаблоны (R58)
    listMyTemplates: vi.fn(),
    getMyTemplateStatus: vi.fn(),
    uploadMyTemplate: vi.fn(),
    downloadMyTemplate: vi.fn(),
    deleteMyTemplate: vi.fn(),
  },
}));

import { api } from '../api';

const MY_TPL = {
  templates: [
    {
      platform: 'yandex',
      category_name: 'Одежда / Футболки',
      file: 'yandex_odezhda_futbolki.xlsx',
      columns: 47,
      uploaded_at: '2026-12-08T10:00:00',
    },
  ],
};

const PERSONAL_STATUS = {
  platform: 'yandex',
  category: 'Одежда / Футболки',
  personal: MY_TPL.templates[0],
  global: { platform: 'yandex', category_name: 'Универсальный (все категории)' },
  source: 'personal',
  effective: MY_TPL.templates[0],
};

const renderPage = (props = {}) =>
  render(
    <TemplatesPage
      onNotify={vi.fn()}
      user={{ id: 5, role: 'user', username: 'seller' }}
      {...props}
    />
  );

describe('TemplatesPage (R58: личные шаблоны + гейтинг админ-формы)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.listOzonTemplatesMeta.mockResolvedValue({ templates: [] });
    api.getSpecNames.mockResolvedValue([]);
    api.listMyTemplates.mockResolvedValue(MY_TPL);
    api.getMyTemplateStatus.mockResolvedValue(PERSONAL_STATUS);
  });

  it('методы api существуют; страница рендерится без TypeError', async () => {
    renderPage();
    await waitFor(() => expect(api.listMyTemplates).toHaveBeenCalled());
    expect(screen.getByText(/Мои шаблоны \(1\)/)).toBeTruthy();
  });

  it('не-админу форма общих эталонов скрыта, личная — доступна', async () => {
    renderPage();
    await waitFor(() => expect(api.listMyTemplates).toHaveBeenCalled());
    // Админ-форма скрыта: показываем замок-подсказку
    expect(screen.getByText(/Загрузка общих эталонов доступна администраторам/i)).toBeTruthy();
    // Личная форма доступна
    expect(screen.getByText(/Сохранить мой шаблон/i)).toBeTruthy();
  });

  it('админу показана форма общих эталонов', async () => {
    renderPage({ user: { id: 1, role: 'admin', username: 'admin' } });
    await waitFor(() => expect(api.listMyTemplates).toHaveBeenCalled());
    expect(screen.getByText(/Сохранить эталон/i)).toBeTruthy();
    expect(screen.queryByText(/Загрузка общих эталонов доступна администраторам/i)).toBeNull();
  });

  it('статус-подсказка: личный шаблон приоритетнее общего эталона', async () => {
    renderPage();
    // фраза разбита <strong>-элементом — матчим по внутреннему фрагменту
    await waitFor(() => expect(screen.getByText(/ваш личный шаблон/i)).toBeTruthy());
    // В подсказке упомянут общий эталон, который перекрыт (фраза встречается
    // и в админ-хинте формы — матчим все вхождения)
    expect(screen.getAllByText(/Универсальный \(все категории\)/).length).toBeGreaterThan(0);
  });

  it('загрузка личного шаблона: вызывает uploadMyTemplate с формой', async () => {
    renderPage();
    await waitFor(() => expect(api.listMyTemplates).toHaveBeenCalled());

    const fileInput = screen.getByPlaceholderText(/Универсальный \(все категории\)/, {
      selector: 'input.form-input',
    }).parentElement.parentElement.querySelector('input[type=file]');
    // В форме личных шаблонов: второй input[type=file] на странице (первый — админский, скрыт у не-админа)
    const fileInputs = document.querySelectorAll('input[type=file]');
    expect(fileInputs.length).toBeGreaterThan(0);
    const myInput = Array.from(fileInputs).find((el) =>
      el.closest('form').textContent.includes('Мои шаблоны')
    );
    fireEvent.change(myInput, { target: { files: [new File(['x'], 'yandex_tpl.xlsx')] } });

    const submit = screen.getByText(/Сохранить мой шаблон/i).closest('button');
    fireEvent.click(submit);

    await waitFor(() => expect(api.uploadMyTemplate).toHaveBeenCalled());
    const [cat, file, platform] = api.uploadMyTemplate.mock.calls[0];
    expect(cat).toBe('Универсальный (все категории)');
    expect(file.name).toBe('yandex_tpl.xlsx');
    expect(platform).toBe('yandex');
  });

  it('409 от дедупа показывается пользователю сообщением', async () => {
    api.uploadMyTemplate.mockRejectedValueOnce(
      new Error('У вас уже загружен этот файл — как личный шаблон «Одежда / Футболки» [yandex].')
    );
    const onNotify = vi.fn();
    renderPage({ onNotify });
    await waitFor(() => expect(api.listMyTemplates).toHaveBeenCalled());

    const fileInputs = Array.from(document.querySelectorAll('input[type=file]')).filter((el) =>
      el.closest('form').textContent.includes('Мои шаблоны')
    );
    fireEvent.change(fileInputs[0], { target: { files: [new File(['x'], 'dup.xlsx')] } });
    fireEvent.click(screen.getByText(/Сохранить мой шаблон/i).closest('button'));

    await waitFor(() => expect(onNotify).toHaveBeenCalled());
    expect(String(onNotify.mock.calls[0][0])).toMatch(/уже загружен этот файл/);
  });
});
