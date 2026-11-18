import type { ActorNode, Choice } from '@/core/schema';
import { findSelectedObjectInIr } from './snapshot';
import type { WorkspaceState } from '../useWorkspaceStore';

const emptyActors: ActorNode[] = [];

export const selectActors = (state: WorkspaceState) => state.ir?.actors ?? emptyActors;

export const selectChoices = (state: WorkspaceState): Choice[] => (
  Object.values(state.backendChoiceGroups).flatMap(group => group.choices ?? [])
);

export const selectSelectedObject = (state: WorkspaceState) => {
  if (state.selectedObject) return state.selectedObject;
  return findSelectedObjectInIr(state.ir, state.selectedObjectId);
};
