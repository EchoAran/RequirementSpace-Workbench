import type { RequirementSpace } from '@/core/schema';
import type { WorkspaceState } from '../useWorkspaceStore';
import type { WorkspaceHydrationData } from '../actions/hydration';

export const buildBranchSwitchResetState = (version: number): Partial<WorkspaceState> => ({
  sessionVersion: version,
  activeChoiceGroup: null,
  activeStaleChoice: null,
  pendingGenerationConflict: null,
  isGeneratingChoices: false,
  generatingChoiceGroupType: null,
  choiceGroupGenerationProgress: null,
  branchLoading: true,
  isLoading: true,
  error: null,
  commitError: null,
  activeShadowDraft: null,
  activeDraft: null,
  activeDraftType: null,
  activeGateCheck: null,
  isGenerating: false,
  isDiagnosing: false,
  editDirty: false,
  dirtyEditors: {},
  pendingBranchRef: null,
  lastWriteBasis: null,
});

export const buildSwitchedBranchState = (
  hydration: WorkspaceHydrationData,
  space: RequirementSpace,
  branchRef: string,
): Partial<WorkspaceState> => ({
  ...hydration,
  backendFindingsLoaded: true,
  currentBranch: null,
  ir: space,
  selectedObject: null,
  selectedObjectId: null,
  selectedNodeId: null,
  selectedSlotId: null,
  highlightTarget: null,
  pendingManualAction: null,
  isLoading: false,
  branchRef,
  lastWriteBasis: null,
  dirtyEditors: {},
});
