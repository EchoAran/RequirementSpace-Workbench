import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { RightObjectPanel } from '../components/shared/RightObjectPanel';
import { useWorkspaceStore } from '../store/useWorkspaceStore';

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: vi.fn() },
  useTranslation: () => ({
    t: (key: string, options?: any) => options?.defaultValue ?? key,
    i18n: { changeLanguage: vi.fn().mockResolvedValue(true), language: 'zh-CN' },
  }),
}));

describe('RightObjectPanel domain rule save', () => {
  const mockUpdateDomainRule = vi.fn();
  const mockDeleteDomainRule = vi.fn();

  beforeEach(() => {
    vi.clearAllMocks();
    useWorkspaceStore.setState({
      ir: {
        projectId: 'project-1',
        domainRules: [
          {
            id: 1,
            logicalUuid: 'rule-uuid-1',
            projectId: 1,
            title: '旧规则标题',
            statement: '旧规则正文',
            origin: 'manual',
            confirmationStatus: 'confirmed',
            links: [],
            childRuleIds: [],
            parentRuleId: null,
            createdAt: '',
            updatedAt: '2026-11-25T00:00:00',
          },
        ],
      } as any,
      selectedObject: { kind: 'rule', id: 1 },
      selectedObjectId: 1,
      updateDomainRule: mockUpdateDomainRule,
      deleteDomainRule: mockDeleteDomainRule,
      setSelectedObject: vi.fn(),
      workspaceCanWrite: () => true,
    } as any);
  });

  it('只提交内容字段，不把已确认状态随普通保存回传', async () => {
    render(
      <MemoryRouter>
        <RightObjectPanel />
      </MemoryRouter>
    );

    fireEvent.change(screen.getByDisplayValue('旧规则标题'), {
      target: { value: '新规则标题' },
    });
    fireEvent.change(screen.getByDisplayValue('旧规则正文'), {
      target: { value: '新规则正文' },
    });

    const saveButton = screen.getAllByRole('button').find((button) =>
      String(button.textContent).includes('rightPanel.saveBtn')
    );
    expect(saveButton).toBeTruthy();
    fireEvent.click(saveButton as HTMLElement);

    await waitFor(() => {
      expect(mockUpdateDomainRule).toHaveBeenCalledWith(1, {
        title: '新规则标题',
        statement: '新规则正文',
        parentRuleId: null,
      });
    });
    const payload = mockUpdateDomainRule.mock.calls[0][1];
    expect(payload).not.toHaveProperty('confirmationStatus');
  });
});
