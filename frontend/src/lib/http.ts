import i18n from '../i18n';

const rawApiUrl = (import.meta.env.VITE_API_URL as string) || '';
const API_BASE_URL = rawApiUrl
  ? (rawApiUrl.endsWith('/api') ? rawApiUrl : `${rawApiUrl.replace(/\/$/, '')}/api`)
  : '/api';

export function buildApiUrl(path: string): string {
  return `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`;
}

// 显式修订目标：写请求的真实目标可能不是当前查看的分支
// （MR 合入写目标分支、Shadow 提交与槽位确认写草稿工作区）。
export interface RevisionTarget {
  project?: string;
  branch?: string;
  // 本次确认的前置修订：写请求携带读取时的版本，优先于共享缓存。
  // 显式 null 表示本次读取没有修订依据，不借用共享缓存。
  revision?: number | null;
}

export interface RequestOptions extends RequestInit {
  params?: Record<string, string | number | boolean | undefined>;
  timeout?: number;
  revisionTarget?: RevisionTarget;
}

class HttpError extends Error {
  status: number;
  statusText: string;
  detail: any;

  constructor(status: number, statusText: string, message: string, detail?: any) {
    super(message);
    this.name = 'HttpError';
    this.status = status;
    this.statusText = statusText;
    this.detail = detail;
  }
}

export { HttpError };

// 401 callback mechanism to avoid circular dependencies with stores
type UnauthorizedCallback = () => void;
const unauthorizedCallbacks: Set<UnauthorizedCallback> = new Set();

// 分支请求上下文：整个项目工作区以 URL 的 branch 为唯一来源。Workspace Store 在切换分支时
// 调用 setRequestBranch，所有随后发出的项目请求自动携带 ?branch=<ref>，无需逐个调用点改参。
let activeProject: string | undefined;
let activeBranch: string | undefined;
let lastResponseModelRevision: number | undefined;

export function setRequestProject(project?: string) {
  activeProject = project;
}

export function getRequestProject(): string | undefined {
  return activeProject;
}

export function setRequestBranch(branch?: string) {
  activeBranch = branch;
}

export function getRequestBranch(): string | undefined {
  return activeBranch;
}

// 模型修订上下文：由当前工作区水合结果提供，写请求原样带回。
// 修订按真实资源（项目 + 分支）绑定：同名分支跨项目、显式其它分支和迟到响应
// 都只影响自己的资源键，不会改写当前工作区的版本。
const branchRevisions = new Map<string, number>();

// 上下文代次：同一资源键在重新水合（或清空）后进入新代次，旧代次请求的响应
// 不能推进新上下文的写入基准；同一代次内仍保留单调 max。
let epochCounter = 0;
let globalEpoch = 0;
const keyEpoch = new Map<string, number>();

function revisionKey(project?: string, branch?: string): string {
  return `${project ?? ''}::${branch ?? ''}`;
}

function epochOf(key: string): number {
  return Math.max(keyEpoch.get(key) ?? 0, globalEpoch);
}

export function setRequestModelRevision(revision?: number) {
  const key = revisionKey(activeProject, activeBranch);
  keyEpoch.set(key, ++epochCounter);
  if (revision === undefined) {
    branchRevisions.delete(key);
  } else {
    branchRevisions.set(key, revision);
  }
}

export function getRequestModelRevision(): number | undefined {
  return branchRevisions.get(revisionKey(activeProject, activeBranch));
}

// 显式目标的权威读取结果（例如合入预览返回的目标工作区修订）写入该资源上下文：
// 只影响被读取的项目/分支，不借用当前查看分支的修订，也不回退到猜测值。
export function primeRequestModelRevision(
  project: string | undefined,
  branch: string | undefined,
  revision: number,
) {
  const key = revisionKey(project, branch);
  keyEpoch.set(key, ++epochCounter);
  const previous = branchRevisions.get(key);
  branchRevisions.set(
    key,
    previous === undefined ? revision : Math.max(previous, revision),
  );
}

export function clearRequestModelRevisions() {
  globalEpoch = ++epochCounter;
  branchRevisions.clear();
}

type RevisionConflictCallback = (detail: any) => void;
const revisionConflictCallbacks: Set<RevisionConflictCallback> = new Set();

export function onRevisionConflict(callback: RevisionConflictCallback) {
  revisionConflictCallbacks.add(callback);
  return () => {
    revisionConflictCallbacks.delete(callback);
  };
}

function applyModelRevisionHeader(response: Response, key: string, epochAtSend: number) {
  // 响应只更新自己所属的资源键与代次；旧上下文或迟到响应不会影响当前工作区。
  if (epochOf(key) !== epochAtSend) return;
  const raw = response.headers.get('X-Model-Revision');
  if (raw === null) return;
  const revision = Number(raw);
  if (!Number.isInteger(revision) || revision < 0) return;
  const previous = branchRevisions.get(key);
  // 单调 max 仅适用于同一资源键的同一代次。
  branchRevisions.set(
    key,
    previous === undefined ? revision : Math.max(previous, revision),
  );
}

function projectFromPath(path: string): string | undefined {
  return /\/projects\/([^/?#]+)/.exec(path)?.[1];
}

export function onUnauthorized(callback: UnauthorizedCallback) {
  unauthorizedCallbacks.add(callback);
  return () => {
    unauthorizedCallbacks.delete(callback);
  };
}

function triggerUnauthorized() {
  unauthorizedCallbacks.forEach(cb => cb());
}

export async function request<T>(url: string, options: RequestOptions = {}): Promise<T> {
  const { params, headers, body, timeout, revisionTarget, ...restOptions } = options;

  // 0. 注入分支请求上下文：支持 url 自带 query 或 params 传参，安全合并无冗余问号。
  const [basePath, existingQuery] = url.split('?');
  const searchParams = new URLSearchParams(existingQuery || '');

  const mergedParams: Record<string, unknown> = { ...(params || {}) };
  if (activeBranch && mergedParams.branch === undefined && !searchParams.has('branch')) {
    mergedParams.branch = activeBranch;
  }

  Object.entries(mergedParams).forEach(([key, val]) => {
    if (val !== undefined && val !== null) {
      searchParams.set(key, String(val));
    }
  });

  const qs = searchParams.toString();
  const queryString = qs ? `?${qs}` : '';
  const fullUrl = `${API_BASE_URL}${basePath}${queryString}`;

  // 2. Set default headers
  const defaultHeaders: Record<string, string> = {
    'Accept': 'application/json',
  };
  const method = (restOptions.method || 'GET').toUpperCase();
  // 版本按真实写入目标读取：显式目标优先，其次 URL 指向的项目 + 最终 URL query 中的分支
  // （params 覆盖 URL query，二者都已合并进 searchParams）。
  const projectAtSend = revisionTarget?.project ?? projectFromPath(basePath) ?? activeProject;
  const branchAtSend = revisionTarget?.branch ?? searchParams.get('branch') ?? activeBranch;
  const revisionKeyAtSend = revisionKey(projectAtSend, branchAtSend);
  const revisionEpochAtSend = epochOf(revisionKeyAtSend);
  // 调用方显式给出的修订（如本次合入预览的目标修订、任务读取时的修订）优先于共享缓存：
  // 缓存可能已被同一分支的其它请求推进，不能用它代替本次确认的版本。显式 null 时
  // 宁可不带修订（服务端 428），也不借用查看分支的缓存。
  const hasExplicitRevision =
    revisionTarget !== undefined && 'revision' in revisionTarget;
  const revisionAtSend = hasExplicitRevision
    ? (revisionTarget?.revision ?? undefined)
    : branchRevisions.get(revisionKeyAtSend);
  if (method !== 'GET' && method !== 'HEAD' && revisionAtSend !== undefined) {
    defaultHeaders['X-Model-Revision'] = String(revisionAtSend);
  }

  let finalBody = body;
  if (body && typeof body === 'object' && !(body instanceof FormData) && !(body instanceof Blob)) {
    defaultHeaders['Content-Type'] = 'application/json';
    finalBody = JSON.stringify(body);
  }

  const config: RequestInit = {
    credentials: 'include',
    ...restOptions,
    headers: {
      ...defaultHeaders,
      ...headers,
    },
    body: finalBody,
  };

  let timeoutId: any = null;
  if (timeout) {
    const controller = new AbortController();
    config.signal = controller.signal;
    timeoutId = setTimeout(() => controller.abort(), timeout);
  }

  try {
    const response = await fetch(fullUrl, config);
    // 只有在明确知道响应属于哪个分支时才回写修订，避免把其它工作区的版本记到查看分支。
    if (branchAtSend !== undefined) {
      applyModelRevisionHeader(response, revisionKeyAtSend, revisionEpochAtSend);
    }
    const responseRevision = response.headers.get('x-model-revision');
    if (responseRevision !== null && Number.isFinite(Number(responseRevision))) {
      lastResponseModelRevision = Number(responseRevision);
    }

    if (response.status === 204) return undefined as T;

    // Check if the response is JSON
    const contentType = response.headers.get('Content-Type') || '';
    const isJson = contentType.includes('application/json');

    let responseData: any = null;
    if (isJson) {
      responseData = await response.json();
    } else {
      responseData = await response.text();
    }

    if (!response.ok) {
      if (response.status === 401) {
        triggerUnauthorized();
      }

      // Extract error detail from FastAPI's typical error response
      let errorMessage = `HTTP Error ${response.status}: ${response.statusText}`;
      let detail: any = null;

      if (responseData && typeof responseData === 'object') {
        detail = responseData.detail;
        if (typeof detail === 'string') {
          errorMessage = detail;
        } else if (Array.isArray(detail)) {
          // FastAPI validation error list
          errorMessage = detail.map((err: any) => `${err.loc.join('.')}: ${err.msg}`).join('; ');
        } else if (responseData.message) {
          errorMessage = responseData.message;
        }
      } else if (typeof responseData === 'string' && responseData.trim()) {
        errorMessage = responseData;
      }

      if (
        response.status === 409
        && detail
        && typeof detail === 'object'
        && detail.code === 'revision_conflict'
      ) {
        revisionConflictCallbacks.forEach(cb => cb(detail));
      }

      throw new HttpError(response.status, response.statusText, errorMessage, detail);
    }

    return responseData as T;
  } catch (error) {
    if (error instanceof HttpError) {
      throw error;
    }
    if (error instanceof Error && error.name === 'AbortError') {
      throw new HttpError(
        504,
        i18n.t('http.timeoutStatus'),
        i18n.t('http.timeoutMessage'),
      );
    }
    // Network or other unexpected errors
    throw new HttpError(
      0,
      i18n.t('http.networkStatus'),
      error instanceof Error ? error.message : i18n.t('http.networkMessage'),
      error
    );
  } finally {
    if (timeoutId) {
      clearTimeout(timeoutId);
    }
  }
}

export function getLastResponseModelRevision(): number | undefined {
  return lastResponseModelRevision;
}

export async function requestWithRevision<T>(
  url: string,
  options: RequestOptions = {},
): Promise<{ data: T; modelRevision?: number }> {
  const data = await request<T>(url, options);
  return { data, modelRevision: getLastResponseModelRevision() };
}

export const http = {
  get: <T>(url: string, params?: Record<string, any>, options?: RequestOptions) =>
    request<T>(url, { method: 'GET', params, ...options }),

  post: <T>(url: string, body?: any, options?: RequestOptions) =>
    request<T>(url, { method: 'POST', body, ...options }),

  put: <T>(url: string, body?: any, options?: RequestOptions) =>
    request<T>(url, { method: 'PUT', body, ...options }),

  putWithRevision: <T>(url: string, body?: any, options?: RequestOptions) =>
    requestWithRevision<T>(url, { method: 'PUT', body, ...options }),

  postWithRevision: <T>(url: string, body?: any, options?: RequestOptions) =>
    requestWithRevision<T>(url, { method: 'POST', body, ...options }),

  patch: <T>(url: string, body?: any, options?: RequestOptions) =>
    request<T>(url, { method: 'PATCH', body, ...options }),

  delete: <T>(url: string, options?: RequestOptions) =>
    request<T>(url, { method: 'DELETE', ...options }),
};
