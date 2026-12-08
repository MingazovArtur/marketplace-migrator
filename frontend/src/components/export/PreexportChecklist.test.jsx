import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import React from 'react';
import PreexportChecklist from './PreexportChecklist';

/* Smoke-тест чеклиста (Коммит 17): рендер radio-статусов, чипы проблем
 * в языке IssuesChips, PATCH по кнопке «Сохранить», дисклеймер. */

vi.mock('../../api', () => ({
  api: {
    runChecks: vi.fn(),
    setCerts: vi.fn(),
  },
}));

import { api } from '../../api';

const CHECKS = {
  success: true,
  platform: 'ozon',
  total: 1,
  issues: [
    {
      product_id: 42,
      issues: [
        {
          field: 'barcode',
          level: 'warning',
          code: 'BARCODE_CHECKSUM',
          message: 'Похоже на EAN-13, но контрольная цифра не сходится',
          fix_hint: 'Проверьте контрольную цифру',
        },
      ],
    },
  ],
  checklist: [
    {
      product_id: 42,
      tnved: '9503002100',
      covered: true,
      required: [
        {
          doc_type: 'certificate',
          doc_label: 'Сертификат соответствия',
          regulation: 'ТР ТС 008/2011',
          note: 'Игрушки',
          status: 'unknown',
          number: null,
          expires_at: null,
        },
      ],
    },
  ],
  barcode_strict: false,
  disclaimer: 'Чеклист справочный и не является юридической консультацией',
};

describe('PreexportChecklist (Коммит 17)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.runChecks.mockResolvedValue(CHECKS);
    api.setCerts.mockResolvedValue({ success: true });
  });

  it('показывает чипы проблем и чеклист с radio-статусами', async () => {
    render(<PreexportChecklist platform="ozon" productIds={[42]} />);

    await waitFor(() => expect(api.runChecks).toHaveBeenCalledWith('ozon', [42]));

    // Чип в языке IssuesChips (код + счётчик)
    expect(await screen.findByText(/штрихкод не сходится/i)).toBeTruthy();
    expect(screen.getByText('1')).toBeTruthy();

    // Чеклист: документ + регламент + 4 radio-статуса + поля номера/срока
    expect(screen.getByText('Сертификат соответствия')).toBeTruthy();
    expect(screen.getByText('ТР ТС 008/2011')).toBeTruthy();
    for (const label of ['Есть', 'Нет', 'Не знаю', 'Не требуется']) {
      expect(screen.getByText(label)).toBeTruthy();
    }
    expect(screen.getByPlaceholderText('номер')).toBeTruthy();
  });

  it('дисклеймер справочности обязателен', async () => {
    render(<PreexportChecklist platform="ozon" productIds={[42]} />);
    expect(
      await screen.findByText(/не является юридической консультацией/i)
    ).toBeTruthy();
  });

  it('PATCH /certs по кнопке «Сохранить» с выбранным статусом', async () => {
    render(<PreexportChecklist platform="ozon" productIds={[42]} />);

    await waitFor(() => expect(api.runChecks).toHaveBeenCalled());

    // Выбираю «Есть» и сохраняю
    fireEvent.click(screen.getByText('Есть'));
    fireEvent.click(screen.getByRole('button', { name: /сохранить/i }));

    await waitFor(() => expect(api.setCerts).toHaveBeenCalled());
    expect(api.setCerts.mock.calls[0][0]).toBe(42);
    expect(api.setCerts.mock.calls[0][1][0]).toMatchObject({
      doc_type: 'certificate',
      status: 'have',
    });
    // После сохранения — перечитали проверки
    await waitFor(() => expect(api.runChecks.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it('без замечаний показывает зелёную сводку', async () => {
    api.runChecks.mockResolvedValue({
      ...CHECKS,
      issues: [],
      checklist: [],
    });
    render(<PreexportChecklist platform="ozon" productIds={[42]} />);
    expect(await screen.findByText(/замечаний нет/i)).toBeTruthy();
  });
});
