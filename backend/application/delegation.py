"""委托授权 scope 目录与共同 Principal 的代理身份。

scope 是外部客户端可被授予的业务能力边界；业务角色、分支可写性和项目成员关系仍由
各自的 owning module 判定。最终权限是两者的交集。scope 目录在应用层维护，HTTP 路由
目录（含 Web/HTTP 映射）在 :mod:`backend.api.capability_catalog` 中单处登记。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from backend.application.errors import ApplicationError
from backend.database.model import OAuthConnectionModel


@dataclass(frozen=True)
class ScopeDefinition:
    scope: str
    title: str
    description: str


SCOPES: tuple[ScopeDefinition, ...] = (
    ScopeDefinition(
        "projects:read",
        "读取项目",
        "读取项目详情、成员、配置、审计与项目列表。",
    ),
    ScopeDefinition(
        "projects:manage",
        "管理项目",
        "更新或删除项目、管理成员与项目配置、推进阶段。",
    ),
    ScopeDefinition(
        "requirements:read",
        "读取需求",
        "读取 What/How/Scope/规则、活动与投影、确认摘要和派生任务状态。",
    ),
    ScopeDefinition(
        "requirements:write",
        "编辑需求",
        "写入需求对象、采纳或拒绝候选、确认内容、提交工作区。",
    ),
    ScopeDefinition(
        "generation:invoke",
        "调用生成",
        "调用模型生成、访谈、感知、原型、Shadow 与建议重算；不保存项目或候选。",
    ),
    ScopeDefinition(
        "collaboration:read",
        "读取协作",
        "读取协作任务与通知。",
    ),
    ScopeDefinition(
        "collaboration:write",
        "处理协作",
        "创建、取消协作任务，提交确认/审核决定，标记通知已读。",
    ),
    ScopeDefinition(
        "versions:read",
        "读取版本",
        "读取分支、提交、差异、影响预览与合并请求。",
    ),
    ScopeDefinition(
        "versions:write",
        "写入版本",
        "创建/改名/删除分支、提交、恢复、创建合并请求、审核与合入、配置合入策略。",
    ),
    ScopeDefinition(
        "knowledge:read",
        "读取知识",
        "读取知识工作区文档与项目知识配置。",
    ),
    ScopeDefinition(
        "knowledge:write",
        "写入知识",
        "上传、更新、删除、重试知识文档，切换项目知识开关。",
    ),
    ScopeDefinition(
        "diagnostics:read",
        "读取诊断",
        "读取质量发现、质量指标与下一步建议。",
    ),
    ScopeDefinition(
        "diagnostics:write",
        "写入诊断",
        "更新发现状态、提交修复与修复草稿处理。",
    ),
    ScopeDefinition(
        "exports:read",
        "导出",
        "导出 JSON/Markdown/SPL 或直接导出调用方提供的结构化数据。",
    ),
    ScopeDefinition(
        "project.create",
        "创建项目",
        "创建项目、确认创建草稿或采纳创建候选；只覆盖本次新建项目。",
    ),
    ScopeDefinition(
        "capabilities:invoke",
        "内联能力",
        "以调用方直接提供的结构化输入执行比较等纯计算能力。",
    ),
)

SCOPE_BY_ID: dict[str, ScopeDefinition] = {scope.scope: scope for scope in SCOPES}
ALL_SCOPES: frozenset[str] = frozenset(SCOPE_BY_ID)

# 资源服务（RFC 9728）宣传的最小 scope 集合。客户端可在此之上请求更多 scope。
PROTECTED_RESOURCE_SCOPES: tuple[str, ...] = tuple(scope.scope for scope in SCOPES)


def parse_scope(value: str | None) -> list[str]:
    if not value:
        return []
    return [item for item in value.split(" ") if item]


def normalize_scope(scopes: list[str] | tuple[str, ...] | set[str]) -> str:
    ordered = [scope for scope in SCOPE_BY_ID if scope in set(scopes)]
    unknown = sorted(set(scopes) - ALL_SCOPES)
    if unknown:
        raise ValueError("unsupported_scope: " + " ".join(unknown))
    return " ".join(ordered)


def ensure_supported_scopes(scopes: list[str]) -> None:
    unknown = [scope for scope in scopes if scope not in SCOPE_BY_ID]
    if unknown:
        raise ValueError("unsupported_scope: " + " ".join(unknown))


def account_aggregate_allowed(delegation) -> bool:
    """Account-wide reads require an all-project delegation, never a selected one."""
    return delegation is None or getattr(delegation, "project_access_mode", "all") == "all"


async def associate_created_project(
    session: AsyncSession, project_public_id: str
) -> None:
    """把本次新建项目关联到当前委托连接；由建项事务内调用，失败整体回滚。

    只扩展 selected 连接；all 连接天然覆盖当前与未来成员项目。连接已在执行时撤销
    则拒绝整次建项，而不是留下无法访问的新项目。
    """
    connection_id = session.info.get("delegated_connection_id")
    if connection_id is None:
        return
    connection = await session.get(OAuthConnectionModel, int(connection_id))
    if connection is None or connection.revoked_at is not None:
        raise ApplicationError("delegation_revoked", 401)
    if connection.project_access_mode != "selected":
        return
    project_ids = list(connection.project_ids_json or [])
    if project_public_id not in project_ids:
        project_ids.append(project_public_id)
        connection.project_ids_json = project_ids
        await session.flush()
