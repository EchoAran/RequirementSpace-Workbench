"""测试客户端的显式修订上下文。

真实 Web 客户端先水合工作区拿到 ``X-Model-Revision``，再带该版本提交。测试需要同一
行为时显式构造这里的客户端：写请求发出前通过 ``GET /hydrate`` 读取目标资源当前修订。

约束（与产品合同一致）：

- 调用方显式提供 ``X-Model-Revision`` 时不覆盖；
- 读取真实服务端水合结果，不猜默认修订、不缓存过期值；
- 收到 409 不重发。需要模拟用户重新读取后再提交时，测试写成第二个显式动作，
  并先独立断言第一次请求确实是 409。
"""

from __future__ import annotations

import re

import httpx

HEADER = "X-Model-Revision"
_PROJECT_PATH = re.compile(r"/api/projects/(?P<project>[^/]+)")
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _merged_query(url: httpx.URL, kwargs: dict, base_params) -> dict:
    """按 httpx 的实际合并顺序解析 query：URL < client.params < 本次请求 params。"""
    merged: dict = dict(url.params.items())
    if base_params is not None:
        merged.update(dict(httpx.QueryParams(base_params).items()))
    request_params = kwargs.get("params")
    if request_params is not None:
        merged.update(dict(httpx.QueryParams(request_params).items()))
    return merged


def _target(
    url: str,
    kwargs: dict,
    default_branch: str | None,
    base_params=None,
) -> tuple[str, str | None] | None:
    parsed = httpx.URL(str(url))
    match = _PROJECT_PATH.search(parsed.path)
    if match is None:
        return None
    branch = _merged_query(parsed, kwargs, base_params).get("branch") or default_branch
    return match.group("project"), str(branch) if branch else None


def _has_revision(kwargs: dict) -> bool:
    return HEADER in httpx.Headers(kwargs.get("headers"))


def _with_revision(kwargs: dict, revision: int) -> dict:
    headers = httpx.Headers(kwargs.get("headers"))
    headers[HEADER] = str(revision)
    kwargs["headers"] = headers
    return kwargs


def _hydration_revision(payload) -> int | None:
    if not isinstance(payload, dict):
        return None
    value = payload.get("modelRevision")
    return value if isinstance(value, int) and value >= 0 else None


class SyncRevisionClient:
    """``TestClient`` 的显式修订上下文包装。"""

    def __init__(self, client, default_branch: str | None = None) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_default_branch", default_branch)

    def __setattr__(self, name, value):
        # 测试常用的 client.params / client.cookies 等设置属于底层传输客户端。
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._client, name, value)

    def _hydrate(self, project: str, branch: str | None) -> int | None:
        params = {"branch": branch} if branch else None
        response = self._client.get(f"/api/projects/{project}/hydrate", params=params)
        if response.status_code != 200:
            return None
        return _hydration_revision(response.json())

    def request(self, method: str, url: str, **kwargs):
        if method.upper() in _WRITE_METHODS and not _has_revision(kwargs):
            target = _target(
                url,
                kwargs,
                self._default_branch,
                getattr(self._client, "params", None),
            )
            if target is not None:
                revision = self._hydrate(*target)
                if revision is not None:
                    kwargs = _with_revision(kwargs, revision)
        return self._client.request(method, url, **kwargs)

    def get(self, url: str, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs):
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs):
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs):
        return self.request("DELETE", url, **kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)


class AsyncRevisionClient:
    """``httpx.AsyncClient`` 的显式修订上下文包装。"""

    def __init__(self, client, default_branch: str | None = None) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_default_branch", default_branch)

    def __setattr__(self, name, value):
        if name.startswith("_"):
            object.__setattr__(self, name, value)
        else:
            setattr(self._client, name, value)

    async def _hydrate(self, project: str, branch: str | None) -> int | None:
        params = {"branch": branch} if branch else None
        response = await self._client.get(f"/api/projects/{project}/hydrate", params=params)
        if response.status_code != 200:
            return None
        return _hydration_revision(response.json())

    async def request(self, method: str, url: str, **kwargs):
        if method.upper() in _WRITE_METHODS and not _has_revision(kwargs):
            target = _target(
                url,
                kwargs,
                self._default_branch,
                getattr(self._client, "params", None),
            )
            if target is not None:
                revision = await self._hydrate(*target)
                if revision is not None:
                    kwargs = _with_revision(kwargs, revision)
        return await self._client.request(method, url, **kwargs)

    async def get(self, url: str, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url: str, **kwargs):
        return await self.request("POST", url, **kwargs)

    async def put(self, url: str, **kwargs):
        return await self.request("PUT", url, **kwargs)

    async def patch(self, url: str, **kwargs):
        return await self.request("PATCH", url, **kwargs)

    async def delete(self, url: str, **kwargs):
        return await self.request("DELETE", url, **kwargs)

    def __getattr__(self, name):
        return getattr(self._client, name)
