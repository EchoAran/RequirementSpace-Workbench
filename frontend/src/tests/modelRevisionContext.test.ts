import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  clearRequestModelRevisions,
  getRequestModelRevision,
  http,
  onRevisionConflict,
  setRequestBranch,
  setRequestModelRevision,
  setRequestProject,
} from '../lib/http';
import { workspaceApi } from '../lib/api';

const jsonResponse = (status: number, body: unknown, revision?: number) => {
  const headers = new Headers({ 'Content-Type': 'application/json' });
  if (revision !== undefined) headers.set('X-Model-Revision', String(revision));
  return new Response(JSON.stringify(body), { status, headers });
};

const sentRevision = (init: RequestInit | undefined) =>
  (init?.headers as Record<string, string> | undefined)?.['X-Model-Revision'];

describe('model revision request context', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    setRequestProject(undefined);
    setRequestBranch(undefined);
    clearRequestModelRevisions();
  });

  it('keeps same-named branches of different projects apart', async () => {
    setRequestProject('project-a');
    setRequestBranch('shared');
    setRequestModelRevision(3);
    let resolveRequest: (value: Response) => void = () => undefined;
    const pending = new Promise<Response>(resolve => {
      resolveRequest = resolve;
    });
    vi.stubGlobal('fetch', vi.fn(() => pending));

    const call = http.post('/projects/project-a/nodes', { name: 'node' });
    // 切换到项目 B 的同名分支并水合到修订 1。
    setRequestProject('project-b');
    setRequestBranch('shared');
    setRequestModelRevision(1);

    resolveRequest(jsonResponse(200, {}, 21));
    await call;

    expect(getRequestModelRevision()).toBe(1);
  });

  it('binds request and response revisions to the branch in the final URL query', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 99));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('p');
    setRequestBranch('B');
    setRequestModelRevision(9);
    setRequestBranch('A');
    setRequestModelRevision(5);

    await http.patch('/projects/p/nodes?branch=B', {});

    expect(sentRevision(fetchMock.mock.calls[0][1] as RequestInit)).toBe('9');
    // B 的响应只更新 B，当前 A 仍持有自己的 5。
    expect(getRequestModelRevision()).toBe(5);
  });

  it('lets request params override the URL query when choosing the revision', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 99));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('p');
    setRequestBranch('B');
    setRequestModelRevision(9);
    setRequestBranch('A');
    setRequestModelRevision(5);

    await http.patch('/projects/p/nodes?branch=A', {}, { params: { branch: 'B' } });

    expect(sentRevision(fetchMock.mock.calls[0][1] as RequestInit)).toBe('9');
    expect(getRequestModelRevision()).toBe(5);
  });

  it('ignores a stale response after leaving and re-entering the same branch', async () => {
    let resolveRequest: (value: Response) => void = () => undefined;
    const pending = new Promise<Response>(resolve => {
      resolveRequest = resolve;
    });
    vi.stubGlobal('fetch', vi.fn(() => pending));
    setRequestProject('p');
    setRequestBranch('shared');
    setRequestModelRevision(1);

    const call = http.patch('/projects/p/nodes', {});

    // 离开到 B，再重新进入 shared 并重新水合：旧请求属于上一代次。
    setRequestBranch('other');
    setRequestModelRevision(7);
    setRequestBranch('shared');
    setRequestModelRevision(1);

    resolveRequest(jsonResponse(200, {}, 2));
    await call;

    expect(getRequestModelRevision()).toBe(1);
  });

  it('ignores a late response that arrives after the context was cleared', async () => {
    let resolveRequest: (value: Response) => void = () => undefined;
    const pending = new Promise<Response>(resolve => {
      resolveRequest = resolve;
    });
    vi.stubGlobal('fetch', vi.fn(() => pending));
    setRequestProject('p');
    setRequestBranch('shared');
    setRequestModelRevision(1);

    const call = http.patch('/projects/p/nodes', {});
    clearRequestModelRevisions();
    setRequestProject('p');
    setRequestBranch('shared');
    setRequestModelRevision(4);

    resolveRequest(jsonResponse(200, {}, 2));
    await call;

    expect(getRequestModelRevision()).toBe(4);
  });

  it('uses the explicit target branch revision and does not pollute the active branch', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 99));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('main');
    setRequestModelRevision(5);

    await http.post('/projects/project-a/nodes', {}, { params: { branch: 'feature-b' } });

    // 显式分支没有已知修订时不能借用当前工作区的修订。
    expect(sentRevision(fetchMock.mock.calls[0][1] as RequestInit)).toBeUndefined();
    expect(getRequestModelRevision()).toBe(5);
  });

  it('ignores revisions returned by requests started on another branch', async () => {
    setRequestProject('p');
    setRequestBranch('a');
    setRequestModelRevision(3);
    let resolveRequest: (value: Response) => void = () => undefined;
    const pending = new Promise<Response>(resolve => {
      resolveRequest = resolve;
    });
    vi.stubGlobal('fetch', vi.fn(() => pending));

    const call = http.post('/projects/p/branches/a/nodes', { name: 'node' });
    setRequestBranch('b');
    setRequestModelRevision(7);

    resolveRequest(jsonResponse(200, {}, 4));
    await call;

    expect(getRequestModelRevision()).toBe(7);
  });

  it('never regresses the revision and stops sending it after a branch switch', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 5));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('p');
    setRequestBranch('a');
    setRequestModelRevision(5);

    await http.post('/projects/p/nodes', {});
    expect(sentRevision(fetchMock.mock.calls[0][1] as RequestInit)).toBe('5');

    fetchMock.mockResolvedValueOnce(jsonResponse(200, {}, 4));
    await http.post('/projects/p/nodes', {});
    expect(getRequestModelRevision()).toBe(5);

    setRequestBranch('b');
    expect(getRequestModelRevision()).toBeUndefined();
    await http.post('/projects/p/nodes', {});
    expect(sentRevision(fetchMock.mock.calls[2][1] as RequestInit)).toBeUndefined();
  });

  it('binds an explicit revision target instead of the viewed branch', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 12));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');
    setRequestModelRevision(4);

    await http.post(
      '/projects/project-a/merge-requests/mr-1/merge',
      {},
      { revisionTarget: { project: 'project-a', branch: 'main' } },
    );

    // 当前查看分支没有 main 的修订：不得借用 viewed 的 4。
    expect(sentRevision(fetchMock.mock.calls[0][1] as RequestInit)).toBeUndefined();

    await http.post(
      '/projects/project-a/merge-requests/mr-1/merge',
      {},
      { revisionTarget: { project: 'project-a', branch: 'main' } },
    );
    // 响应只更新显式的目标分支，当前查看分支保持不变。
    expect(getRequestModelRevision()).toBe(4);
    setRequestBranch('main');
    expect(getRequestModelRevision()).toBe(12);
  });

  it('keeps two target branches with different revisions apart', async () => {
    const fetchMock = vi.fn<typeof fetch>(async () => jsonResponse(200, {}, 30));
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('p');
    setRequestBranch('draft-branch');
    setRequestModelRevision(7);
    setRequestBranch('other-branch');
    setRequestModelRevision(2);
    setRequestBranch('viewed');
    setRequestModelRevision(1);

    await http.post('/projects/p/shadow-drafts/d-1/commit', undefined, {
      revisionTarget: { project: 'p', branch: 'draft-branch' },
    });
    const first = fetchMock.mock.calls[0][1] as RequestInit;
    expect(sentRevision(first)).toBe('7');

    await http.post('/projects/p/shadow-drafts/d-1/commit', undefined, {
      revisionTarget: { project: 'p', branch: 'other-branch' },
    });
    const second = fetchMock.mock.calls[1][1] as RequestInit;
    expect(sentRevision(second)).toBe('2');

    // 响应回写各自的目标分支，查看分支不受影响。
    setRequestBranch('draft-branch');
    expect(getRequestModelRevision()).toBe(30);
    setRequestBranch('other-branch');
    expect(getRequestModelRevision()).toBe(30);
    setRequestBranch('viewed');
    expect(getRequestModelRevision()).toBe(1);
  });

  it('surfaces revision conflicts without retrying the write', async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse(409, {
        detail: { code: 'revision_conflict', current_model_revision: 9 },
      }),
    );
    vi.stubGlobal('fetch', fetchMock);
    let detail: Record<string, unknown> | null = null;
    const unsubscribe = onRevisionConflict(value => {
      detail = value;
    });
    setRequestProject('p');
    setRequestBranch('a');
    setRequestModelRevision(2);

    await expect(http.post('/projects/p/nodes', {})).rejects.toBeTruthy();
    unsubscribe();

    expect(detail).toEqual({ code: 'revision_conflict', current_model_revision: 9 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('merges into an unhydrated target branch using the revision from the preview', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/merge-preview')) {
        return jsonResponse(200, {
          merge_base_public_id: 'base-1',
          source_head_public_id: 'src-1',
          target_head_public_id: 'tgt-1',
          target_model_revision: 7,
          conflict_count: 0,
          conflicts: [],
          auto_merged_summary: {},
        });
      }
      return jsonResponse(200, { status: 'merged' }, 8);
    });
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');
    setRequestModelRevision(3);

    const preview = await workspaceApi.getMergePreview('project-a', 'mr-1', 'main');
    await workspaceApi.performMerge(
      'project-a',
      'mr-1',
      {
        resolutions: [],
        merge_base_public_id: preview.merge_base_public_id ?? undefined,
        source_head_public_id: preview.source_head_public_id ?? undefined,
        target_head_public_id: preview.target_head_public_id ?? undefined,
      },
      'main',
      preview.target_model_revision,
    );

    const mergeCall = fetchMock.mock.calls.find(([url]) =>
      String(url).split('?')[0].endsWith('/merge'),
    );
    // 目标分支从未水合：合入携带预览给出的目标修订，而不是当前查看分支的 3。
    expect(sentRevision(mergeCall?.[1] as RequestInit)).toBe('7');
    expect(getRequestModelRevision()).toBe(3);
    setRequestBranch('main');
    expect(getRequestModelRevision()).toBe(8);
  });

  it('stops at the revision conflict when the target moved after the preview', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/merge-preview')) {
        return jsonResponse(200, {
          merge_base_public_id: 'base-1',
          source_head_public_id: 'src-1',
          target_head_public_id: 'tgt-1',
          target_model_revision: 7,
          conflict_count: 0,
          conflicts: [],
          auto_merged_summary: {},
        });
      }
      return jsonResponse(409, {
        detail: { code: 'revision_conflict', workspace_id: 1, current_model_revision: 8 },
      });
    });
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');
    setRequestModelRevision(3);

    const preview = await workspaceApi.getMergePreview('project-a', 'mr-1', 'main');
    await expect(
      workspaceApi.performMerge(
        'project-a',
        'mr-1',
        {
          resolutions: [],
          merge_base_public_id: preview.merge_base_public_id ?? undefined,
          source_head_public_id: preview.source_head_public_id ?? undefined,
          target_head_public_id: preview.target_head_public_id ?? undefined,
        },
        'main',
        preview.target_model_revision,
      ),
    ).rejects.toBeTruthy();

    const mergeCalls = fetchMock.mock.calls.filter(([url]) =>
      String(url).split('?')[0].endsWith('/merge'),
    );
    expect(mergeCalls).toHaveLength(1);
    expect(sentRevision(mergeCalls[0][1] as RequestInit)).toBe('7');
  });

  it('keeps the confirmed preview revision when the same branch cache advanced', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/merge-preview')) {
        return jsonResponse(200, {
          merge_base_public_id: 'base-1',
          source_head_public_id: 'src-1',
          target_head_public_id: 'tgt-1',
          target_model_revision: url.includes('mr-2') ? 8 : 7,
          conflict_count: 0,
          conflicts: [],
          auto_merged_summary: {},
        });
      }
      return jsonResponse(200, { status: 'merged' }, 9);
    });
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');

    const first = await workspaceApi.getMergePreview('project-a', 'mr-1', 'main');
    await workspaceApi.getMergePreview('project-a', 'mr-2', 'main');
    setRequestBranch('main');
    expect(getRequestModelRevision()).toBe(8);
    setRequestBranch('viewed');

    await workspaceApi.performMerge(
      'project-a',
      'mr-1',
      {
        resolutions: [],
        merge_base_public_id: first.merge_base_public_id ?? undefined,
        source_head_public_id: first.source_head_public_id ?? undefined,
        target_head_public_id: first.target_head_public_id ?? undefined,
      },
      'main',
      first.target_model_revision,
    );

    const mergeCall = fetchMock.mock.calls.find(([url]) =>
      String(url).split('?')[0].endsWith('/merge'),
    );
    // 缓存已被 MR2 的预览推进到 8，MR1 仍提交自己确认的 7。
    expect(sentRevision(mergeCall?.[1] as RequestInit)).toBe('7');
  });

  it('decides a task with the workspace revision captured on read', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
      jsonResponse(200, { id: 11 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');
    setRequestModelRevision(3);

    await workspaceApi.decideTask(
      'project-a',
      11,
      { decision: 'approve' },
      { branch: 'feature/task', revision: 12 },
    );

    const call = fetchMock.mock.calls[0];
    expect(sentRevision(call[1] as RequestInit)).toBe('12');
    // 当前查看分支的缓存既不参与发送，也不被本次响应改写。
    expect(getRequestModelRevision()).toBe(3);
  });

  it('sends no revision for a task whose workspace revision was never read', async () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) =>
      jsonResponse(200, { id: 11 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    setRequestProject('project-a');
    setRequestBranch('viewed');
    setRequestModelRevision(3);

    await workspaceApi.decideTask(
      'project-a',
      11,
      { decision: 'approve' },
      { branch: null, revision: null },
    );

    const call = fetchMock.mock.calls[0];
    expect(sentRevision(call[1] as RequestInit)).toBeUndefined();
  });
});
