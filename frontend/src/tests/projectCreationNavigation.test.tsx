import { renderWithEffects as render } from './renderWithEffects';
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { useWorkspaceStore } from '../store/useWorkspaceStore';
import { ProjectOnboarding } from '../pages/ProjectOnboarding';
import { buildProjectRouteWithBranch } from '../core/selectors';

const navigate = vi.hoisted(() => vi.fn());

vi.mock('react-router-dom', () => ({
  useNavigate: () => navigate,
  useLocation: () => ({ pathname: '/onboarding', state: null }),
  Link: ({ children, to }: any) => <a href={to}>{children}</a>,
}));

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: vi.fn() },
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'zh-CN', changeLanguage: vi.fn() },
  }),
}));

describe('project creation navigation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('buildProjectRouteWithBranch keeps the editable branch in the URL', () => {
    expect(buildProjectRouteWithBranch('project-9', '/overview', 'task-7')).toBe(
      '/projects/project-9/overview?branch=task-7'
    );
    expect(buildProjectRouteWithBranch('project-9', '/overview', 'main')).toBe(
      '/projects/project-9/overview'
    );
  });

  it('blank creation navigates to the returned editable branch instead of bare main', async () => {
    const createBlankWorkspace = vi.fn().mockResolvedValue('project-9');
    useWorkspaceStore.setState({
      createBlankWorkspace,
      initCreationWorkspace: vi.fn().mockResolvedValue(undefined),
      loadCreationDocuments: vi.fn().mockResolvedValue(undefined),
      creationWorkspaceId: null,
      creationDocuments: [],
      branchRef: 'task-7',
      activeDraft: null,
      isLoading: false,
      isGenerating: false,
      isGeneratingChoices: false,
    } as any);

    await render(<ProjectOnboarding />);

    fireEvent.change(screen.getByPlaceholderText('onboarding.projectNamePlaceholder'), {
      target: { value: '新项目' },
    });
    fireEvent.change(screen.getByPlaceholderText('onboarding.promptPlaceholder'), {
      target: { value: '初始意图' },
    });
    fireEvent.click(screen.getByText('onboarding.btnCreateBlank'));

    await waitFor(() => {
      expect(createBlankWorkspace).toHaveBeenCalledWith('新项目', '', '初始意图');
    });
    await waitFor(() => {
      expect(navigate).toHaveBeenCalledWith('/projects/project-9/overview?branch=task-7');
    });
  });
});
