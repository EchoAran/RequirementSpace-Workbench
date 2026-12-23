import { renderWithEffects as render } from './renderWithEffects';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, screen } from '@testing-library/react';
import { RightObjectPanel } from '../components/shared/RightObjectPanel';
import { useWorkspaceStore } from '../store/useWorkspaceStore';
import { useAuthStore } from '../store/useAuthStore';
import { workspaceApi } from '../lib/api';

describe('parentless business feature in the right panel', () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    useWorkspaceStore.setState({ ir: null, selectedObject: null, selectedObjectId: null });
  });

  it('edits the selected feature name/description instead of the project identity', async () => {
    vi.spyOn(workspaceApi, 'listProjectMembers').mockResolvedValue([]);
    useAuthStore.setState({
      user: { id: 7, email: 'owner@example.com', role: 'user' } as any,
      isAuthenticated: true,
    });
    const feature = {
      kind: 'feature',
      featureId: 1,
      featureName: '预约自提',
      featureDescription: '预约后到点自提',
      actorIds: [],
      parentId: null,
      childrenIds: [],
      scenarios: [],
      scope: null,
      confirmationStatus: 'needs_confirmation',
    };
    useWorkspaceStore.setState({
      ir: {
        projectId: 'project-1',
        projectName: 'Project X',
        projectDescription: 'Project identity description',
        actors: [],
        features: [feature],
        businessObjects: [],
        flows: [],
      } as any,
      selectedObject: feature as any,
      selectedObjectId: 1,
      loadProjectTasks: vi.fn(),
    });
    await render(<RightObjectPanel />);
    expect(screen.getByDisplayValue('预约自提')).toBeDefined();
    expect(screen.getByDisplayValue('预约后到点自提')).toBeDefined();
    expect(screen.queryByDisplayValue('Project X')).toBeNull();
  });
});
