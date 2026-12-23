"""A05 内容指纹：纯业务投影，排除物理 ID、布局、时间戳与确认状态。

指纹只依赖逻辑引用和直接业务字段。依赖表用于说明内容变化会影响哪些确认对象；
失效判定始终以当前指纹对比决定时的指纹为准，不依赖客户端回传。
"""

from __future__ import annotations

import base64
import hashlib
import json

import sqlalchemy as sa

from backend.database.model import (
    ActorModel,
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    FeatureModel,
    FeatureRelationModel,
    FlowModel,
    FlowStepModel,
    FlowTransitionModel,
    ScenarioAcceptanceCriterionModel,
    ScenarioModel,
    ScopeModel,
)

CONFIRMATION_KINDS = {
    "actor",
    "feature",
    "scope",
    "scenario",
    "acceptance_criterion",
    "business_object",
    "business_object_attribute",
    "flow",
    "flow_step",
}

# 对象 -> 直接参与其内容指纹的对象/关系。不是递归闭包；场景不递归验收标准全部兄弟项。
FINGERPRINT_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "actor": ("actor",),
    "feature": ("feature", "feature_actor", "feature_relation", "actor"),
    "scope": ("scope", "feature"),
    "scenario": (
        "scenario",
        "scenario_acceptance_criterion",
        "feature",
        "actor",
    ),
    "acceptance_criterion": (
        "acceptance_criterion",
        "scenario",
        "feature",
        "actor",
    ),
    "business_object": ("business_object", "business_object_attribute"),
    "business_object_attribute": ("business_object_attribute", "business_object"),
    "flow": (
        "flow",
        "flow_step",
        "flow_transition",
        "actor",
        "business_object",
    ),
    "flow_step": (
        "flow_step",
        "flow",
        "actor",
        "business_object",
        "flow_step_actor",
        "flow_step_input_business_object",
        "flow_step_output_business_object",
        "flow_transition",
        "rule_link",
    ),
    "flow_transition": (
        "flow_transition",
        "flow",
        "flow_step",
        "rule_link",
    ),
}

_MODEL_BY_KIND = {
    "actor": ActorModel,
    "feature": FeatureModel,
    "scope": ScopeModel,
    "scenario": ScenarioModel,
    "acceptance_criterion": ScenarioAcceptanceCriterionModel,
    "business_object": BusinessObjectModel,
    "business_object_attribute": BusinessObjectAttributeModel,
    "flow": FlowModel,
    "flow_step": FlowStepModel,
}


def _stable_binary(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(value)).decode("ascii")
    return str(value)


async def _actor_projection(session, actor_id: int | None) -> dict | None:
    actor = await session.get(ActorModel, actor_id) if actor_id is not None else None
    if actor is None:
        return None
    return {
        "logical_uuid": actor.logical_uuid,
        "name": actor.name or "",
        "description": actor.description or "",
    }


async def _business_object_identity(
    session, object_id: int | None, workspace_id: int
) -> dict | None:
    obj = await session.get(BusinessObjectModel, object_id) if object_id else None
    if obj is None:
        return None
    attributes = (
        await session.execute(
            sa.select(BusinessObjectAttributeModel)
            .where(
                BusinessObjectAttributeModel.business_object_id == obj.id,
                BusinessObjectAttributeModel.workspace_id == workspace_id,
            )
            .order_by(BusinessObjectAttributeModel.name)
        )
    ).scalars().all()
    return {
        "logical_uuid": obj.logical_uuid,
        "name": obj.name or "",
        "description": obj.description or "",
        "attributes": [
            {
                "name": attribute.name or "",
                "description": attribute.description or "",
                "data_type": attribute.data_type or "",
                "example": attribute.example or "",
            }
            for attribute in attributes
        ],
    }


async def _feature_identity(session, feature_id: int | None) -> dict | None:
    feature = await session.get(FeatureModel, feature_id) if feature_id else None
    if feature is None:
        return None
    return {
        "logical_uuid": feature.logical_uuid,
        "name": feature.name or "",
        "description": feature.description or "",
    }


async def _logical_uuid(session, model, row_id: int | None) -> str | None:
    if row_id is None:
        return None
    return await session.scalar(
        sa.select(model.logical_uuid).where(model.id == row_id)
    )


def _canonical_hash(projection: dict) -> str:
    payload = json.dumps(
        projection,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def _feature_projection(session, node) -> dict:
    parent_id = await session.scalar(
        sa.select(FeatureRelationModel.parent_feature_id).where(
            FeatureRelationModel.child_feature_id == node.id,
            FeatureRelationModel.workspace_id == node.workspace_id,
        )
    )
    actor_ids = (
        await session.execute(
            sa.text(
                "select actor_id from feature_actor where feature_id = :id "
                "order by actor_id"
            ),
            {"id": node.id},
        )
    ).scalars().all()
    parent = await session.get(FeatureModel, parent_id) if parent_id else None
    actor_rows = [
        await _actor_projection(session, actor_id) for actor_id in actor_ids
    ]
    return {
        "name": node.name or "",
        "description": node.description or "",
        "parent": (
            {
                "logical_uuid": parent.logical_uuid,
                "name": parent.name or "",
                "description": parent.description or "",
            }
            if parent is not None
            else None
        ),
        "actors": sorted(
            [row for row in actor_rows if row is not None],
            key=lambda item: item["logical_uuid"],
        ),
    }


async def _scenario_projection(session, node) -> dict:
    criteria = (
        await session.execute(
            sa.select(
                ScenarioAcceptanceCriterionModel.content,
                ScenarioAcceptanceCriterionModel.position,
            )
            .where(
                ScenarioAcceptanceCriterionModel.scenario_id == node.id,
                ScenarioAcceptanceCriterionModel.workspace_id
                == node.workspace_id,
            )
            .order_by(ScenarioAcceptanceCriterionModel.position)
        )
    ).all()
    actor = (
        await session.get(ActorModel, node.actor_id)
        if node.actor_id is not None
        else None
    )
    feature = (
        await session.get(FeatureModel, node.feature_id)
        if node.feature_id is not None
        else None
    )
    return {
        "name": node.name or "",
        "content": node.content or "",
        "feature": (
            {
                "logical_uuid": feature.logical_uuid,
                "name": feature.name or "",
                "description": feature.description or "",
            }
            if feature is not None
            else None
        ),
        "actor": (
            {
                "logical_uuid": actor.logical_uuid,
                "name": actor.name or "",
                "description": actor.description or "",
            }
            if actor is not None
            else None
        ),
        "acceptance_criteria": [
            {"content": content or "", "position": position}
            for content, position in criteria
        ],
    }


async def _acceptance_criterion_projection(session, node) -> dict:
    parent = await session.get(ScenarioModel, node.scenario_id)
    feature = (
        await session.get(FeatureModel, parent.feature_id)
        if parent is not None and parent.feature_id is not None
        else None
    )
    actor = (
        await session.get(ActorModel, parent.actor_id)
        if parent is not None and parent.actor_id is not None
        else None
    )
    return {
        "content": node.content or "",
        "position": node.position,
        "scenario": (
            {
                "logical_uuid": parent.logical_uuid,
                "name": parent.name or "",
                "content": parent.content or "",
                "feature": (
                    {
                        "logical_uuid": feature.logical_uuid,
                        "name": feature.name or "",
                        "description": feature.description or "",
                    }
                    if feature is not None
                    else None
                ),
                "actor": (
                    {
                        "logical_uuid": actor.logical_uuid,
                        "name": actor.name or "",
                        "description": actor.description or "",
                    }
                    if actor is not None
                    else None
                ),
            }
            if parent is not None
            else None
        ),
    }


async def _business_object_projection(session, node) -> dict:
    attributes = (
        await session.execute(
            sa.select(BusinessObjectAttributeModel)
            .where(
                BusinessObjectAttributeModel.business_object_id == node.id,
                BusinessObjectAttributeModel.workspace_id == node.workspace_id,
            )
            .order_by(BusinessObjectAttributeModel.name)
        )
    ).scalars().all()
    return {
        "name": node.name or "",
        "description": node.description or "",
        "attributes": [
            {
                "name": attribute.name or "",
                "description": attribute.description or "",
                "data_type": attribute.data_type or "",
                "example": attribute.example or "",
            }
            for attribute in attributes
        ],
    }


async def _rule_links(
    session, kind: str, logical_uuid: str, workspace_id: int
) -> list[dict]:
    rows = (
        await session.execute(
            sa.text(
                "select r.logical_uuid, r.title, r.statement, "
                "l.link_purpose, l.context_text "
                "from rule_links l join domain_rules r on r.id = l.rule_id "
                "where l.target_kind = :kind "
                "and l.target_logical_uuid = :logical_uuid "
                "and l.workspace_id = :workspace_id "
                "order by r.logical_uuid, l.link_purpose"
            ),
            {
                "kind": kind,
                "logical_uuid": logical_uuid,
                "workspace_id": workspace_id,
            },
        )
    ).all()
    return [
        {
            "logical_uuid": rule,
            "title": title or "",
            "statement": statement or "",
            "purpose": purpose,
            "context": context or "",
        }
        for rule, title, statement, purpose, context in rows
    ]


async def _flow_step_relation_ids(session, step) -> tuple[list[int], list[int], list[int]]:
    actor_ids = (
        await session.execute(
            sa.text(
                "select actor_id from flow_step_actor where flow_step_id = :id "
                "order by actor_id"
            ),
            {"id": step.id},
        )
    ).scalars().all()
    input_ids = (
        await session.execute(
            sa.text(
                "select business_object_id from flow_step_input_business_object "
                "where flow_step_id = :id order by business_object_id"
            ),
            {"id": step.id},
        )
    ).scalars().all()
    output_ids = (
        await session.execute(
            sa.text(
                "select business_object_id from flow_step_output_business_object "
                "where flow_step_id = :id order by business_object_id"
            ),
            {"id": step.id},
        )
    ).scalars().all()
    return list(actor_ids), list(input_ids), list(output_ids)


async def _flow_projection(session, node) -> dict:
    steps = (
        await session.execute(
            sa.select(FlowStepModel)
            .where(
                FlowStepModel.flow_id == node.id,
                FlowStepModel.workspace_id == node.workspace_id,
            )
            .order_by(FlowStepModel.position)
        )
    ).scalars().all()
    transitions = (
        await session.execute(
            sa.select(FlowTransitionModel)
            .where(
                FlowTransitionModel.flow_id == node.id,
                FlowTransitionModel.workspace_id == node.workspace_id,
            )
            .order_by(FlowTransitionModel.position)
        )
    ).scalars().all()
    step_uuids = {step.id: step.logical_uuid for step in steps}
    step_entries = []
    for step in steps:
        actor_ids, input_ids, output_ids = await _flow_step_relation_ids(
            session, step
        )
        actors = []
        for actor_id in actor_ids:
            row = await _actor_projection(session, actor_id)
            if row is not None:
                actors.append(row)
        inputs = []
        for object_id in input_ids:
            row = await _business_object_identity(session, object_id, node.workspace_id)
            if row is not None:
                inputs.append(row)
        outputs = []
        for object_id in output_ids:
            row = await _business_object_identity(session, object_id, node.workspace_id)
            if row is not None:
                outputs.append(row)
        step_entries.append(
            {
                "logical_uuid": step.logical_uuid,
                "position": step.position,
                "name": step.name or "",
                "description": step.description or "",
                "step_type": step.step_type or "",
                "actors": sorted(actors, key=lambda item: item["logical_uuid"]),
                "inputs": sorted(inputs, key=lambda item: item["logical_uuid"]),
                "outputs": sorted(outputs, key=lambda item: item["logical_uuid"]),
                "rules": await _rule_links(
                    session, "flow_step", step.logical_uuid, step.workspace_id
                ),
            }
        )
    transition_entries = []
    for transition in transitions:
        transition_entries.append(
            {
                "logical_uuid": transition.logical_uuid,
                "source": step_uuids.get(transition.source_step_id),
                "target": step_uuids.get(transition.target_step_id),
                "label": transition.label or "",
                "condition": transition.condition_text or "",
                "is_default": transition.is_default,
                "position": transition.position,
                "tags": sorted(set(transition.semantic_tags or [])),
                "rules": await _rule_links(
                    session,
                    "flow_transition",
                    transition.logical_uuid,
                    transition.workspace_id,
                ),
            }
        )
    return {
        "name": node.name or "",
        "description": node.description or "",
        "steps": step_entries,
        "transitions": transition_entries,
        "rules": await _rule_links(
            session, "flow", node.logical_uuid, node.workspace_id
        ),
    }


async def _flow_step_projection(session, node) -> dict:
    actor_ids, input_ids, output_ids = await _flow_step_relation_ids(session, node)
    actors = []
    for actor_id in actor_ids:
        row = await _actor_projection(session, actor_id)
        if row is not None:
            actors.append(row)
    inputs = []
    for object_id in input_ids:
        row = await _business_object_identity(session, object_id, node.workspace_id)
        if row is not None:
            inputs.append(row)
    outputs = []
    for object_id in output_ids:
        row = await _business_object_identity(session, object_id, node.workspace_id)
        if row is not None:
            outputs.append(row)

    incoming = (
        await session.execute(
            sa.select(FlowTransitionModel.logical_uuid).where(
                FlowTransitionModel.target_step_id == node.id,
                FlowTransitionModel.workspace_id == node.workspace_id,
            )
        )
    ).scalars().all()
    outgoing = (
        await session.execute(
            sa.select(FlowTransitionModel.logical_uuid).where(
                FlowTransitionModel.source_step_id == node.id,
                FlowTransitionModel.workspace_id == node.workspace_id,
            )
        )
    ).scalars().all()
    return {
        "name": node.name or "",
        "description": node.description or "",
        "position": node.position,
        "step_type": node.step_type or "",
        "flow": await _logical_uuid(session, FlowModel, node.flow_id),
        "actors": sorted(actors, key=lambda item: item["logical_uuid"]),
        "inputs": sorted(inputs, key=lambda item: item["logical_uuid"]),
        "outputs": sorted(outputs, key=lambda item: item["logical_uuid"]),
        "incoming": sorted(incoming),
        "outgoing": sorted(outgoing),
        "rules": await _rule_links(
            session, "flow_step", node.logical_uuid, node.workspace_id
        ),
    }


async def _flow_transition_projection(session, node) -> dict:
    return {
        "label": node.label or "",
        "condition": node.condition_text or "",
        "is_default": node.is_default,
        "position": node.position,
        "tags": sorted(set(node.semantic_tags or [])),
        "flow": await _logical_uuid(session, FlowModel, node.flow_id),
        "source": await _logical_uuid(session, FlowStepModel, node.source_step_id),
        "target": await _logical_uuid(session, FlowStepModel, node.target_step_id),
        "rules": await _rule_links(
            session, "flow_transition", node.logical_uuid, node.workspace_id
        ),
    }


async def ensure_node_workspace(session, kind: str, node) -> int | None:
    """历史/种子数据可能只给子对象父级工作区；指纹和绑定必须落到同一工作区。"""
    if getattr(node, "workspace_id", None) is not None:
        return node.workspace_id
    parent = None
    if kind == "scope":
        parent = await session.get(FeatureModel, node.feature_id)
    elif kind == "acceptance_criterion":
        parent = await session.get(ScenarioModel, node.scenario_id)
    elif kind == "business_object_attribute":
        parent = await session.get(BusinessObjectModel, node.business_object_id)
    elif kind == "flow_step":
        parent = await session.get(FlowModel, node.flow_id)
    if parent is not None and parent.workspace_id is not None:
        node.workspace_id = parent.workspace_id
    return getattr(node, "workspace_id", None)


async def build_fingerprint(session, kind: str, node) -> tuple[dict, str]:
    if kind not in CONFIRMATION_KINDS:
        raise ValueError(f"unsupported confirmation kind: {kind}")
    await ensure_node_workspace(session, kind, node)
    if kind == "actor":
        projection = {
            "name": node.name or "",
            "description": node.description or "",
        }
    elif kind == "feature":
        projection = await _feature_projection(session, node)
    elif kind == "scope":
        projection = {
            "feature": await _feature_identity(session, node.feature_id),
            "positive_summary": node.positive_summary or "",
            "negative_summary": node.negative_summary or "",
            "positive_picture": _stable_binary(node.positive_picture),
            "negative_picture": _stable_binary(node.negative_picture),
            "kano_category": node.kano_category or "",
            "kano_category_name": node.kano_category_name or "",
            "status": node.status or "",
            "reason": node.reason or "",
        }
    elif kind == "scenario":
        projection = await _scenario_projection(session, node)
    elif kind == "acceptance_criterion":
        projection = await _acceptance_criterion_projection(session, node)
    elif kind == "business_object":
        projection = await _business_object_projection(session, node)
    elif kind == "business_object_attribute":
        parent = await session.get(BusinessObjectModel, node.business_object_id)
        projection = {
            "name": node.name or "",
            "description": node.description or "",
            "data_type": node.data_type or "",
            "example": node.example or "",
            "business_object": parent.logical_uuid if parent else None,
        }
    elif kind == "flow":
        projection = await _flow_projection(session, node)
    elif kind == "flow_step":
        projection = await _flow_step_projection(session, node)
    else:
        projection = await _flow_transition_projection(session, node)
    return projection, _canonical_hash(projection)


async def load_node_by_identity(
    session,
    *,
    project_id: int,
    kind: str,
    workspace_id: int,
    logical_uuid: str | None = None,
    node_id: int | None = None,
):
    model = _MODEL_BY_KIND.get(kind)
    if model is None:
        return None
    conditions = [
        model.workspace_id == workspace_id,
        sa.or_(
            model.logical_uuid == logical_uuid
            if logical_uuid is not None
            else sa.false(),
            model.id == node_id if node_id is not None else sa.false(),
        ),
    ]
    node = await session.scalar(sa.select(model).where(*conditions))
    if node is None:
        return None
    if hasattr(node, "project_id") and node.project_id != project_id:
        return None
    return node


async def load_node_by_physical_id(
    session,
    *,
    project_id: int,
    kind: str,
    node_id: int,
):
    """旧开发数据/测试种子没有 workspace 时的只读回退，不作为新决定的目标解析。"""
    model = _MODEL_BY_KIND.get(kind)
    if model is None:
        return None
    node = await session.get(model, node_id)
    if node is None:
        return None
    if getattr(node, "project_id", None) not in (None, project_id):
        return None
    await ensure_node_workspace(session, kind, node)
    return node
