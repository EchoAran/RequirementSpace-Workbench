"""GraphPatch 适配器：把补丁编译成类型化需求操作，交给共同执行链落库。

补丁只是外部生成结果的一种交换格式；持久化仍由领域写入规则完成，因此不再直接写
ORM 或关联表，也不自行登记模型修订。
"""

from typing import Any

from sqlalchemy import select

from backend.api.modules.requirements_core.application.operations import (
    CREATE,
    DELETE,
    LINK,
    UPDATE,
    RequirementOperation,
    RequirementRef,
    execute_requirement_operations,
)
from backend.database.model import ConfirmationStatus, FeatureModel, ScopeModel


class GraphPatchEngine:
    async def apply_patch(self, project_id: int, patch: dict, session, workspace_id: int) -> None:
        """把补丁编译成一组类型化操作，在当前事务内一次执行。"""
        operations = await self.compile_operations(
            project_id, patch, session, workspace_id=workspace_id
        )
        if not operations:
            return
        await execute_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=operations,
            confirmation_status=ConfirmationStatus.AI_ASSUMPTION.value,
        )

    async def compile_operations(
        self, project_id: int, patch: dict, session, *, workspace_id: int
    ) -> list[RequirementOperation]:
        """按删除、新增、更新、关联的顺序编译补丁；临时引用原样变成组内 client_ref。"""
        operations: list[RequirementOperation] = []

        for node in patch.get("deleteNodes", []) or []:
            kind = node.get("kind")
            node_id = node.get("id") or node.get(f"{kind}Id") or node.get(f"{kind}_id")
            if not kind or node_id is None:
                continue
            operations.append(
                RequirementOperation(
                    op=DELETE,
                    kind=kind,
                    ref=_patch_ref(kind, node_id),
                )
            )

        for node in patch.get("addNodes", []) or []:
            operation = await self._compile_add(project_id, node, session, workspace_id)
            if operation is not None:
                operations.append(operation)

        for node in patch.get("updateNodes", []) or []:
            operation = await self._compile_update(project_id, node, session, workspace_id)
            if operation is not None:
                operations.append(operation)

        for link in patch.get("addLinks", []) or []:
            operation = _compile_link(link)
            if operation is not None:
                operations.append(operation)

        return operations

    async def _compile_add(
        self, project_id: int, node: dict, session, workspace_id: int
    ) -> RequirementOperation | None:
        kind = node.get("kind")
        temp_id = node.get("temp_id") or node.get("tempId") or node.get("id")
        client_ref = _patch_temp_ref(temp_id)
        if kind == "actor":
            return RequirementOperation(
                op=CREATE,
                kind="actor",
                client_ref=client_ref,
                fields=_pick(node, ("name", "actorName"), ("description", "actorDescription")),
            )
        if kind == "feature":
            fields = _pick(node, ("name", "featureName"), ("description", "featureDescription"))
            parent_id = node.get("parent_id") or node.get("parentId")
            if parent_id is not None:
                fields["parent"] = _patch_ref("feature", parent_id)
            return RequirementOperation(
                op=CREATE, kind="feature", client_ref=client_ref, fields=fields
            )
        if kind == "scenario":
            feature_id = node.get("feature_id") or node.get("featureId")
            actor_id = node.get("actor_id") or node.get("actorId")
            if feature_id is None or actor_id is None:
                raise ValueError("Scenario node insertion requires feature_id and actor_id")
            fields = _pick(node, ("name", "scenarioName"), ("content", "scenarioContent"))
            fields["feature"] = _patch_ref("feature", feature_id)
            fields["actor"] = _patch_ref("actor", actor_id)
            return RequirementOperation(
                op=CREATE, kind="scenario", client_ref=client_ref, fields=fields
            )
        if kind == "business_object":
            return RequirementOperation(
                op=CREATE,
                kind="business_object",
                client_ref=client_ref,
                fields=_pick(
                    node,
                    ("name", "businessObjectName", "boName"),
                    ("description", "businessObjectDescription", "boDescription"),
                ),
            )
        if kind == "flow":
            return RequirementOperation(
                op=CREATE,
                kind="flow",
                client_ref=client_ref,
                fields=_pick(node, ("name", "flowName"), ("description", "flowDescription")),
            )
        if kind == "business_object_attribute":
            business_object_id = node.get("business_object_id") or node.get("businessObjectId")
            name = node.get("name", "")
            if not name:
                raise ValueError("business_object_attribute requires name")
            fields: dict[str, Any] = {
                "name": name,
                "description": node.get("description", ""),
                "data_type": node.get("data_type") or node.get("type") or "string",
                "example": node.get("example", ""),
            }
            if business_object_id is not None:
                fields["business_object"] = _patch_ref("business_object", business_object_id)
            return RequirementOperation(
                op=CREATE,
                kind="business_object_attribute",
                client_ref=client_ref,
                fields=fields,
            )
        return None

    async def _compile_update(
        self, project_id: int, node: dict, session, workspace_id: int
    ) -> RequirementOperation | None:
        kind = node.get("kind")
        node_id = node.get("id") or node.get(f"{kind}Id") or node.get(f"{kind}_id")
        if not kind or node_id is None:
            return None
        if kind == "scope":
            scope = await session.scalar(
                select(ScopeModel)
                .join(FeatureModel, ScopeModel.feature_id == FeatureModel.id)
                .where(
                    ScopeModel.id == int(node_id),
                    FeatureModel.project_id == project_id,
                    FeatureModel.workspace_id == workspace_id,
                )
            )
            if scope is None:
                return None
            fields = _pick(node, ("status", "scopeStatus", "scope_status"), ("reason",))
            fields.setdefault("status", scope.status)
            return RequirementOperation(
                op=UPDATE,
                kind="scope",
                ref=RequirementRef(kind="feature", row_id=int(scope.feature_id)),
                fields=fields,
            )
        if kind == "scenario":
            fields = _pick(node, ("name", "scenarioName"), ("content", "scenarioContent"))
            feature_id = node.get("feature_id") or node.get("featureId")
            actor_id = node.get("actor_id") or node.get("actorId")
            if feature_id is not None:
                fields["feature"] = _patch_ref("feature", feature_id)
            if actor_id is not None:
                fields["actor"] = _patch_ref("actor", actor_id)
            return RequirementOperation(
                op=UPDATE, kind="scenario", ref=_patch_ref("scenario", node_id), fields=fields
            )
        if kind in {"actor", "feature", "business_object", "flow"}:
            aliases = {
                "actor": (("name", "actorName"), ("description", "actorDescription")),
                "feature": (("name", "featureName"), ("description", "featureDescription")),
                "business_object": (
                    ("name", "businessObjectName", "boName"),
                    ("description", "businessObjectDescription", "boDescription"),
                ),
                "flow": (("name", "flowName"), ("description", "flowDescription")),
            }[kind]
            return RequirementOperation(
                op=UPDATE,
                kind=kind,
                ref=_patch_ref(kind, node_id),
                fields=_pick(node, *aliases),
            )
        return None


def _pick(node: dict, *aliases: tuple[str, ...]) -> dict[str, Any]:
    """从补丁节点取字段：只有真正出现的键才进入操作，避免把缺省值写成修改。"""
    fields: dict[str, Any] = {}
    for alias in aliases:
        for key in alias:
            if key in node:
                fields[alias[0]] = node[key]
                break
    return fields


def _patch_temp_ref(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value)
    if ":" in text:
        text = text.split(":", 1)[1]
    return text


def _patch_ref(kind: str, value: Any) -> RequirementRef:
    """补丁里的既有对象用物理主键，组内临时引用用 client_ref。"""
    text = str(value)
    if ":" in text:
        head, _, tail = text.partition(":")
        if head in {"actor", "feature", "scenario", "flow", "business_object", "flow_step"}:
            return _patch_ref(head, tail)
    if text.isdigit():
        return RequirementRef(kind=kind, row_id=int(text))
    return RequirementRef(kind=kind, client_ref=text)


def _compile_link(link: dict) -> RequirementOperation | None:
    source = link.get("sourceId") or link.get("source_id") or link.get("source")
    target = link.get("targetId") or link.get("target_id") or link.get("target")
    link_type = link.get("type") or link.get("relationType") or link.get("relation_type")
    if not source or not target:
        return None
    if link_type in ("feature_actor_relation", "feature_actor"):
        if "actor" in str(source) or "feature" in str(target):
            feature_ref, actor_ref = _patch_ref("feature", target), _patch_ref("actor", source)
        else:
            feature_ref, actor_ref = _patch_ref("feature", source), _patch_ref("actor", target)
        return RequirementOperation(
            op=LINK, kind="feature_actor", ref=feature_ref, target=actor_ref
        )
    if link_type in ("flow_feature_relation", "flow_feature"):
        if "feature" in str(source) or "flow" in str(target):
            flow_ref, feature_ref = _patch_ref("flow", target), _patch_ref("feature", source)
        else:
            flow_ref, feature_ref = _patch_ref("flow", source), _patch_ref("feature", target)
        return RequirementOperation(
            op=LINK, kind="flow_feature", ref=flow_ref, target=feature_ref
        )
    return None
