import { afterEach, describe, expect, it } from 'vitest';
import { useWorkspaceStore } from '../store/useWorkspaceStore';

describe('dirty editor ownership', () => {
  afterEach(() => {
    useWorkspaceStore.setState({
      editDirty: false,
      dirtyEditors: {},
      pendingBranchRef: null,
      editDiscardVersion: 0,
    });
  });

  it('keeps one editor dirty when another editor closes', () => {
    const store = useWorkspaceStore.getState();
    store.setEditDirty(true, 'what-ac:1');
    store.setEditDirty(true, 'right-ac:1');
    expect(useWorkspaceStore.getState().editDirty).toBe(true);

    useWorkspaceStore.getState().setEditDirty(false, 'what-ac:1');
    expect(useWorkspaceStore.getState().editDirty).toBe(true);
    expect(useWorkspaceStore.getState().dirtyEditors).toEqual({ 'right-ac:1': true });

    useWorkspaceStore.getState().setEditDirty(false, 'right-ac:1');
    expect(useWorkspaceStore.getState().editDirty).toBe(false);
    expect(useWorkspaceStore.getState().dirtyEditors).toEqual({});
  });

  it('blocks branch switching while any editor is dirty and clears all owners on explicit discard', () => {
    useWorkspaceStore.getState().setEditDirty(true, 'what-ac:1');
    useWorkspaceStore.getState().setEditDirty(true, 'right-ac:2');
    expect(useWorkspaceStore.getState().requestBranchSwitch('review-b')).toBe(false);
    expect(useWorkspaceStore.getState().pendingBranchRef).toBe('review-b');

    useWorkspaceStore.getState().setPendingBranchRef(null);
    useWorkspaceStore.getState().discardPendingEdits();
    expect(useWorkspaceStore.getState().editDirty).toBe(false);
    expect(useWorkspaceStore.getState().dirtyEditors).toEqual({});
    expect(useWorkspaceStore.getState().pendingBranchRef).toBeNull();
    expect(useWorkspaceStore.getState().editDiscardVersion).toBe(1);
  });
});
