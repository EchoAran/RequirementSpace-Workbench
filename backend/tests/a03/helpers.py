"""A03 用例共用的真实 HTTP 调用与数据库断言辅助。"""

from httpx import AsyncClient

DEFAULT_PASSWORD = "password123"


async def register(client: AsyncClient, email: str) -> int:
    response = await client.post(
        "/api/auth/register",
        json={"email": email, "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return int(response.json()["id"])


async def login(client: AsyncClient, email: str) -> None:
    response = await client.post(
        "/api/auth/login",
        json={"email": email, "password": DEFAULT_PASSWORD},
    )
    assert response.status_code == 200, response.text


async def provision(
    client: AsyncClient,
    *,
    name: str = "A03 项目",
    intent: str = "构建需求空间工作台",
    description: str | None = None,
    branch_name: str | None = None,
    knowledge_refs: list[str] | None = None,
    idempotency_key: str | None = None,
):
    payload: dict = {"name": name, "initial_intent": intent}
    if description is not None:
        payload["description"] = description
    if branch_name is not None:
        payload["initial_branch_name"] = branch_name
    if knowledge_refs:
        payload["knowledge_refs"] = knowledge_refs
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    return await client.post("/api/blank_projects", json=payload, headers=headers)


async def create_knowledge_workspace(client: AsyncClient) -> str:
    response = await client.post("/api/knowledge_workspaces")
    assert response.status_code in (200, 201), response.text
    return response.json()["public_id"]


async def add_member(client: AsyncClient, project_id: str, email: str, role: str) -> None:
    response = await client.post(
        f"/api/projects/{project_id}/members",
        json={"email": email, "role": role},
    )
    assert response.status_code == 200, response.text


async def create_actor(
    client: AsyncClient,
    project_id: str,
    branch_ref: str,
    *,
    name: str,
    revision: int | None = None,
):
    headers = {"X-Model-Revision": str(revision)} if revision is not None else None
    return await client.post(
        f"/api/projects/{project_id}/actors",
        params={"branch": branch_ref},
        json={"name": name, "description": f"{name} 描述"},
        headers=headers,
    )
