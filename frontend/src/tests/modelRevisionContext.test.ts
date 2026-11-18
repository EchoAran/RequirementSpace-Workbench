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
});
