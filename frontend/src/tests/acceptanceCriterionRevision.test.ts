import { afterEach, describe, expect, it, vi } from 'vitest';
import { useWorkspaceStore } from '../store/useWorkspaceStore';
import { workspaceApi } from '../lib/api';

const criterion = {
  kind: 'acceptance_criterion',
  criterionId: 3,
  criterionContent: 'Given a buyer, When they pay, Then order succeeds',
  confirmationStatus: 'needs_confirmation',
  updatedAt: '2026-12-18T10:00:00',
};

const state = () => ({
  ir: {
    projectId: 'project-1',
    features: [
      {
        featureId: 1,
        parentId: null,
        scenarios: [
          {
            scenarioId: 2,
            acceptanceCriteria: [criterion],
          },
        ],
      },
    ],
  } as any,
  branchRef: 'feature-a',
  sessionVersion: 4,
  modelRevision: 9,
  lastWriteBasis: null,
  refreshWorkspace: vi.fn().mockResolvedValue(undefined),
  currentBranch: {
    public_id: 'feature-a',
    name: 'feature-a',
    permissions: { can_write: true },
  } as any,
});

describe('acceptance criterion local write basis', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('sends the opening revision and updates the local basis after success', async () => {
    const update = vi
      .spyOn(workspaceApi, 'updateAcceptanceCriterion' as any)
      .mockResolvedValue({ data: { updatedAt: '2026-12-18T10:00:01' }, modelRevision: 10 } as any);
    useWorkspaceStore.setState(state());
    const saved = await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(
      1, 2, 3, 'new content', {
        projectId: 'project-1',
        branchRef: 'feature-a',
        lastSeenUpdatedAt: '2026-12-18T10:00:00',
        modelRevision: 9,
      },
    );
    expect(update).toHaveBeenCalledWith(
      'project-1', 2, 3,
      { content: 'new content', last_seen_updated_at: '2026-12-18T10:00:00' },
      'feature-a', 9,
    );
    expect(saved).toMatchObject({ ok: true, basis: { kind: 'acceptance_criterion', id: 3, modelRevision: 10, beforeRevision: 9 } });
    expect(useWorkspaceStore.getState().lastWriteBasis).toMatchObject({
      kind: 'acceptance_criterion',
      id: 3,
      projectId: 'project-1',
      branchRef: 'feature-a',
      sessionVersion: 4,
      modelRevision: 10,
      beforeRevision: 9,
    });
  });

  it('keeps the opening revision for consecutive local saves after the first success', async () => {
    const update = vi
      .spyOn(workspaceApi, 'updateAcceptanceCriterion' as any)
      .mockResolvedValueOnce({ data: { updatedAt: '2026-12-18T10:00:01' }, modelRevision: 10 } as any)
      .mockResolvedValueOnce({ data: { updatedAt: '2026-12-18T10:00:02' }, modelRevision: 11 } as any);
    useWorkspaceStore.setState(state());
    await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(1, 2, 3, 'first', {
      projectId: 'project-1', branchRef: 'feature-a', lastSeenUpdatedAt: 't0', modelRevision: 9,
    });
    await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(1, 2, 3, 'second', {
      projectId: 'project-1', branchRef: 'feature-a', lastSeenUpdatedAt: 't1', modelRevision: 10,
    });
    expect(update).toHaveBeenNthCalledWith(2, 'project-1', 2, 3, { content: 'second', last_seen_updated_at: 't1' }, 'feature-a', 10);
    expect(useWorkspaceStore.getState().lastWriteBasis).toMatchObject({ modelRevision: 11, beforeRevision: 10 });
  });

  it('uses the refreshed object timestamp as the confirmed basis after a successful save', async () => {
    vi.spyOn(workspaceApi, 'updateAcceptanceCriterion' as any).mockResolvedValue({
      data: { criterionId: 3, content: 'updated content' }, modelRevision: 10,
    } as any);
    useWorkspaceStore.setState({
      ...state(),
      refreshWorkspace: vi.fn(async () => {
        useWorkspaceStore.setState({
          ir: {
            projectId: 'project-1',
            features: [
              {
                featureId: 1,
                parentId: null,
                scenarios: [
                  {
                    scenarioId: 2,
                    acceptanceCriteria: [{ ...criterion, criterionContent: 'updated content', updatedAt: '2026-12-18T10:00:09' }],
                  },
                ],
              },
            ],
          } as any,
        });
      }),
    });
    const saved = await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(
      1, 2, 3, 'updated content', {
        projectId: 'project-1',
        branchRef: 'feature-a',
        lastSeenUpdatedAt: '2026-12-18T10:00:00',
        modelRevision: 9,
      },
    );
    expect(saved.basis.updatedAt).toBe('2026-12-18T10:00:09');
    expect(useWorkspaceStore.getState().lastWriteBasis?.updatedAt).toBe('2026-12-18T10:00:09');
  });

  it('does not regress the local basis when an older success response arrives late', async () => {
    vi.spyOn(workspaceApi, 'updateAcceptanceCriterion' as any).mockResolvedValue({
      data: { updatedAt: '2026-12-18T10:00:00' }, modelRevision: 9,
    } as any);
    const base = state();
    useWorkspaceStore.setState({
      ...base,
      lastWriteBasis: {
        kind: 'acceptance_criterion', id: 3, updatedAt: '2026-12-18T10:00:01',
        modelRevision: 10, beforeRevision: 9, projectId: 'project-1', branchRef: 'feature-a', sessionVersion: 4,
      },
    });
    await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(1, 2, 3, 'older', {
      projectId: 'project-1', branchRef: 'feature-a', lastSeenUpdatedAt: 't1', modelRevision: 10,
    });
    expect(useWorkspaceStore.getState().lastWriteBasis?.modelRevision).toBe(10);
  });

  it('pins the opening project/branch and does not write the current branch with an old draft revision', async () => {
    const update = vi
      .spyOn(workspaceApi, 'updateAcceptanceCriterion' as any)
      .mockResolvedValue({ data: { updatedAt: '2026-12-18T10:00:01' }, modelRevision: 10 } as any);
    const base = state();
    useWorkspaceStore.setState({
      ...base,
      branchRef: 'feature-b',
      modelRevision: 9,
      currentBranch: {
        public_id: 'feature-b', name: 'feature-b', permissions: { can_write: true },
      } as any,
    });
    const result = await (useWorkspaceStore.getState().updateAcceptanceCriterion as any)(
      1, 2, 3, 'old draft', {
        projectId: 'project-1',
        branchRef: 'feature-a',
        lastSeenUpdatedAt: '2026-12-18T10:00:00',
        modelRevision: 9,
      },
    );
    expect(update).toHaveBeenCalledWith(
      'project-1', 2, 3,
      { content: 'old draft', last_seen_updated_at: '2026-12-18T10:00:00' },
      'feature-a', 9,
    );
    expect(result).toEqual({ ok: false, basis: null });
    expect(useWorkspaceStore.getState().lastWriteBasis).toBeNull();
  });

  it('creates with the opening draft project, branch and revision and returns the confirmed basis', async () => {
    const create = vi
      .spyOn(workspaceApi as any, 'createAcceptanceCriterion')
      .mockResolvedValue({
        data: {
          criterion_id: 4,
          scenario_id: 2,
          content: 'Given a new rule, When it runs, Then it is recorded',
          position: 1,
        },
        modelRevision: 10,
      } as any);
    useWorkspaceStore.setState({
      ...state(),
      refreshWorkspace: vi.fn(async () => {
        useWorkspaceStore.setState({
          ir: {
            projectId: 'project-1',
            features: [
              {
                featureId: 1,
                parentId: null,
                scenarios: [
                  {
                    scenarioId: 2,
                    acceptanceCriteria: [
                      criterion,
                      {
                        kind: 'acceptance_criterion',
                        criterionId: 4,
                        criterionContent: 'Given a new rule, When it runs, Then it is recorded',
                        updatedAt: '2026-12-18T10:00:10',
                      },
                    ],
                  },
                ],
              },
            ],
          } as any,
        });
      }),
    });
    const result = await (useWorkspaceStore.getState().addAcceptanceCriterion as any)(
      1, 2, 'Given a new rule, When it runs, Then it is recorded', {
        projectId: 'project-1',
        branchRef: 'feature-a',
        modelRevision: 9,
      },
    );
    expect(create).toHaveBeenCalledWith(
      'project-1', 2,
      { content: 'Given a new rule, When it runs, Then it is recorded' },
      'feature-a', 9,
    );
    expect(result).toMatchObject({
      ok: true,
      basis: {
        kind: 'acceptance_criterion',
        id: 4,
        updatedAt: '2026-12-18T10:00:10',
        modelRevision: 10,
        beforeRevision: 9,
        projectId: 'project-1',
        branchRef: 'feature-a',
      },
    });
    expect(useWorkspaceStore.getState().lastWriteBasis).toMatchObject({
      kind: 'acceptance_criterion',
      id: 4,
      modelRevision: 10,
      beforeRevision: 9,
    });
  });

  it('returns an explicit failure for a create 409 without retrying or changing the local basis', async () => {
    const create = vi
      .spyOn(workspaceApi as any, 'createAcceptanceCriterion')
      .mockRejectedValue(Object.assign(new Error('revision_conflict'), { status: 409 }));
    const base = state();
    useWorkspaceStore.setState({ ...base, lastWriteBasis: null });
    const result = await (useWorkspaceStore.getState().addAcceptanceCriterion as any)(
      1, 2, 'Given an old draft, When saved, Then conflict', {
        projectId: 'project-1',
        branchRef: 'feature-a',
        modelRevision: 9,
      },
    );
    expect(create).toHaveBeenCalledTimes(1);
    expect(create).toHaveBeenCalledWith(
      'project-1', 2,
      { content: 'Given an old draft, When saved, Then conflict' },
      'feature-a', 9,
    );
    expect(result).toEqual({ ok: false, basis: null });
    expect(useWorkspaceStore.getState().error).toBe('store.ac.parallelConflict');
    expect(useWorkspaceStore.getState().lastWriteBasis).toBeNull();
  });
});
