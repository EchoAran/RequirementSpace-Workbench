import { useEffect } from 'react';
import { buildApiUrl } from '@/lib/http';
import { useWorkspaceStore } from '@/store/useWorkspaceStore';

type StreamNotice = { cursor: string; modelRevision: number; reason?: string; reloadRequired?: boolean };

/**
 * Opens an authorized SSE stream for the explicit project/branch context.
 * Events never carry authoritative content; they trigger the formal project
 * read. Dirty forms keep local input and only mark an external update pending.
 */
export function ActivityStreamSync() {
  const projectId = useWorkspaceStore((s) => s.ir?.projectId);
  const branchRef = useWorkspaceStore((s) => s.branchRef);
  const sessionVersion = useWorkspaceStore((s) => s.sessionVersion);
  const hydrationCursor = useWorkspaceStore((s) => s.activityCursor);

  useEffect(() => {
    if (!projectId || !branchRef || typeof EventSource === 'undefined') return undefined;
    let disposed = false;
    let source: EventSource | null = null;
    let retry: number | undefined;
    let cursor: string | null = null;

    const connect = () => {
      if (disposed) return;
      const params = new URLSearchParams({ branch: branchRef });
      const startCursor = cursor ?? hydrationCursor;
      if (startCursor) params.set('after', startCursor);
      source = new EventSource(buildApiUrl(`/projects/${projectId}/events?${params.toString()}`), {
        withCredentials: true,
      });
      const ready = (event: MessageEvent) => {
        const data = JSON.parse(event.data) as StreamNotice;
        cursor = data.cursor;
        window.dispatchEvent(new CustomEvent('workspace-sync-ready', { detail: data }));
      };
      const activity = (event: MessageEvent) => {
        const data = JSON.parse(event.data) as Record<string, unknown>;
        window.dispatchEvent(new CustomEvent('workspace-activity', { detail: data }));
        const state = useWorkspaceStore.getState();
        if (state.sessionVersion !== sessionVersion) return;
        if (state.editDirty) {
          state.setExternalUpdatePending(true);
          void state.refreshWorkspace();
          return;
        }
        if (state.isGenerating) {
          state.setExternalUpdatePending(true);
          return;
        }
        state.setExternalUpdatePending(false);
        void state.refreshWorkspace();
      };
      const updateCursor = (event: MessageEvent) => {
        const data = JSON.parse(event.data) as { cursor: string };
        cursor = data.cursor;
      };
      const reload = (event: MessageEvent) => {
        const data = JSON.parse(event.data) as StreamNotice;
        cursor = data.cursor;
        window.dispatchEvent(new CustomEvent('workspace-sync-reload', { detail: data }));
        const state = useWorkspaceStore.getState();
        if (state.editDirty) {
          state.setExternalUpdatePending(true);
          void state.refreshWorkspace();
          return;
        }
        state.setExternalUpdatePending(false);
        void state.refreshWorkspace();
      };
      const revoked = (event: MessageEvent) => {
        window.dispatchEvent(new CustomEvent('workspace-sync-revoked', { detail: JSON.parse(event.data) }));
        source?.close();
      };
      source.addEventListener('ready', ready as EventListener);
      source.addEventListener('activity', activity as EventListener);
      source.addEventListener('cursor', updateCursor as EventListener);
      source.addEventListener('cursor_expired', reload as EventListener);
      source.addEventListener('revoked', revoked as EventListener);
      source.onerror = () => {
        source?.close();
        if (disposed) return;
        retry = window.setTimeout(connect, 2000);
      };
    };

    connect();
    return () => {
      disposed = true;
      if (retry) window.clearTimeout(retry);
      source?.close();
    };
  }, [projectId, branchRef, sessionVersion, hydrationCursor]);

  return null;
}
