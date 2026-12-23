import { describe, expect, it, vi, afterEach } from 'vitest';
import { getChildCapabilities, getFeatureParentOptions, getRootCapabilities } from '../core/selectors';
import { useWorkspaceStore } from '../store/useWorkspaceStore';
import { workspaceApi } from '../lib/api';

const feature = (featureId: number, parentId: number | null, featureName: string) => ({
  kind: 'feature',
  featureId,
  featureName,
  featureDescription: `${featureName} description`,
  actorIds: [],
  parentId,
  childrenIds: [],
  scenarios: [],
  scope: null,
  confirmationStatus: 'needs_confirmation',
  updatedAt: '2026-12-18T00:00:00',
});

describe('feature forest root semantics', () => {
  it('returns a single parentless business feature as the visible root', () => {
    const space = { features: [feature(1, null, '预约自提')] } as any;
    expect(getRootCapabilities(space).map((item) => item.featureId)).toEqual([1]);
    expect(getChildCapabilities(space, 1)).toEqual([]);
  });

  it('returns every parentless business feature instead of hiding the first one', () => {
    const space = {
      features: [feature(1, null, '预约自提'), feature(2, null, '会员中心')],
    } as any;
    expect(getRootCapabilities(space).map((item) => item.featureId)).toEqual([1, 2]);
  });

  it('keeps all nodes reachable in the existing three-layer tree', () => {
    const space = {
      features: [
        feature(1, null, 'Checkout'),
        feature(2, 1, 'Place order'),
        feature(3, 2, 'Submit order'),
      ],
    } as any;
    expect(getRootCapabilities(space).map((item) => item.featureId)).toEqual([1]);
    expect(getChildCapabilities(space, 1).map((item) => item.featureId)).toEqual([2]);
    expect(getChildCapabilities(space, 2).map((item) => item.featureId)).toEqual([3]);
  });

  it('offers every real feature as a parent option in hierarchy order', () => {
    const single = { features: [feature(1, null, '预约自提')] } as any;
    expect(getFeatureParentOptions(single).map((item) => item.featureId)).toEqual([1]);

    const multiple = {
      features: [feature(1, null, '预约自提'), feature(2, null, '会员中心')],
    } as any;
    expect(getFeatureParentOptions(multiple).map((item) => item.featureId)).toEqual([1, 2]);

    const threeLayer = {
      features: [
        feature(1, null, 'Checkout'),
        feature(2, 1, 'Place order'),
        feature(3, 2, 'Submit order'),
      ],
    } as any;
    expect(getFeatureParentOptions(threeLayer).map((item) => item.featureId)).toEqual([1, 2, 3]);
  });
});

describe('Web manual feature creation preserves the explicit parent choice', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('creates a second parentless business feature without attaching it to the first root', async () => {
    const createFeature = vi
      .spyOn(workspaceApi, 'createFeature')
      .mockResolvedValue({} as any);
    const refreshWorkspace = vi.fn().mockResolvedValue(undefined);
    useWorkspaceStore.setState({
      ir: {
        projectId: 'project-1',
        features: [feature(1, null, '预约自提')],
      } as any,
      branchRef: 'task-1',
      sessionVersion: 1,
      refreshWorkspace,
      currentBranch: {
        public_id: 'task-1',
        name: 'task-1',
        permissions: { can_write: true },
      } as any,
    });
    await useWorkspaceStore.getState().addFeature('会员中心', '第二个业务功能', null);
    expect(createFeature).toHaveBeenCalledWith('project-1', {
      name: '会员中心',
      description: '第二个业务功能',
      parent_id: null,
    });
    expect(refreshWorkspace).toHaveBeenCalled();
  });
});
