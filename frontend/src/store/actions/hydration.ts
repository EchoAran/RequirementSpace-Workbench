import { workspaceApi } from '@/lib/api';
import type { ChoiceGroup, RequirementSpace } from '@/core/schema';
import { mapChoiceGroupResponse } from '../workspace/choice';
import { loadBackendFindingsAndViews } from '../workspace/snapshot';
import type { WorkspaceState } from '../useWorkspaceStore';

export type WorkspaceHydrationData = Awaited<ReturnType<typeof loadBackendFindingsAndViews>> & {
  backendChoiceGroups: Record<string, ChoiceGroup>;
  projectDetail?: RequirementSpace;
  stageProgress?: WorkspaceState['stageProgress'];
  modelRevision: number;
  activityCursor: string;
};

export const loadWorkspaceHydration = async (
  projectId: string,
  expectedVersion: number,
  getState: () => WorkspaceState,
  branchRef = getState().branchRef,
): Promise<WorkspaceHydrationData | null> => {
  // Load all branch data together before changing the active workspace.
  const [hydrationRes] = await Promise.all([
    workspaceApi.getWorkspaceHydration(projectId, branchRef),
    getState().loadAuditLogs(projectId).catch((err) => {
      console.warn('Failed to load audit logs:', err);
    }),
  ]);

  if (getState().sessionVersion !== expectedVersion) return null;

  const backendChoiceGroups: Record<string, ChoiceGroup> = {};
  if (Array.isArray(hydrationRes?.choiceGroups)) {
    for (const group of hydrationRes.choiceGroups) {
      const choiceGroup = mapChoiceGroupResponse(group);
      backendChoiceGroups[choiceGroup.id] = choiceGroup;
    }
  }

  const rawFindingsByView = hydrationRes.findingsByView as any;
  return {
    projectDetail: hydrationRes.projectDetail,
    stageProgress: hydrationRes.stageProgress ?? null,
    backendFindings: hydrationRes.backendFindings || [],
    findingsByView: {
      issues: rawFindingsByView?.issues || [],
      next_action: rawFindingsByView?.nextAction || [],
      gate: rawFindingsByView?.gate || [],
      health: rawFindingsByView?.health || [],
    },
    backendChoiceGroups,
    modelRevision: hydrationRes.modelRevision,
    activityCursor: hydrationRes.activityCursor,
  };
};

export const buildOpenedWorkspaceState = (
  space: RequirementSpace,
  hydration: WorkspaceHydrationData,
): Partial<WorkspaceState> => ({
  currentSystemView: 'workspace',
  activePage: '/overview',
  initialPrompt: space.userRequirements,
  ...hydration,
  backendFindingsLoaded: true,
  ir: hydration.projectDetail || space,
  selectedObject: null,
  selectedObjectId: null,
  selectedNodeId: null,
  selectedSlotId: null,
  highlightTarget: null,
  pendingManualAction: null,
  isLoading: false,
});
