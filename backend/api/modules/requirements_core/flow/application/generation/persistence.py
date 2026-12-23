from sqlalchemy import select

from backend.database.model import (
    BusinessObjectAttributeModel,
    BusinessObjectModel,
    DomainRuleModel,
    RuleLinkPurpose,
)


async def create_business_objects(
    session,
    project_id: int,
    items: list[dict],
    workspace_id: int,
) -> dict:
    models_by_number = {}
    for item in items:
        obj_id = item.get("object_id") or item.get("id")
        logical_uuid = item.get("logical_uuid")
        existing_model = None

        if obj_id is not None:
            stmt = select(BusinessObjectModel).where(
                BusinessObjectModel.project_id == project_id,
                BusinessObjectModel.id == int(obj_id),
            )
            stmt = stmt.where(BusinessObjectModel.workspace_id == workspace_id)
            res = await session.execute(stmt)
            existing_model = res.scalar_one_or_none()
            if existing_model is None:
                raise ValueError(f"business_object_not_found: id {obj_id}")
        elif logical_uuid is not None:
            stmt = select(BusinessObjectModel).where(
                BusinessObjectModel.project_id == project_id,
                BusinessObjectModel.logical_uuid == str(logical_uuid),
            )
            stmt = stmt.where(BusinessObjectModel.workspace_id == workspace_id)
            res = await session.execute(stmt)
            existing_model = res.scalar_one_or_none()
            if existing_model is None:
                raise ValueError(
                    f"business_object_not_found: logical_uuid {logical_uuid}"
                )

        if existing_model is not None:
            # Reused existing business object (strictly NOT duplicating it)
            # NOTE: Never auto-merge by name alone without explicit ID or logical UUID!
            models_by_number[item["business_object_number"]] = existing_model
        else:
            model = BusinessObjectModel(
                project_id=project_id,
                workspace_id=workspace_id,
                name=item["business_object_name"],
                description=item["business_object_description"],
                confirmation_status="ai_assumption",
            )
            session.add(model)
            models_by_number[item["business_object_number"]] = model

    await session.flush()
    return models_by_number


async def persist_flow_generation_draft(
    draft: dict,
    session,
    workspace_id: int,
) -> dict:
    """把已声明的生成结果编译成类型化操作，经共同执行链落库。

    BO 复用按 id/logical_uuid 定位，属性按既有名称去重；流程、步骤、转移、关系与规则
    关联都走同一执行器。整个批次同一事务，任一引用或结构错误都整批回滚。
    """
    from backend.api.modules.requirements_core.application.operations import (
        apply_requirement_operations,
    )
    from backend.database.model import (
        ActorModel,
        BranchWorkspaceModel,
        FeatureModel,
    )

    project_id = draft["project_id"]
    business_object_items = draft["business_objects"]
    flows = draft["flows"]

    workspace = await session.get(BranchWorkspaceModel, workspace_id)
    if workspace is None or workspace.project_id != project_id:
        raise ValueError("project_not_found")

    actor_rows = await session.execute(
        select(ActorModel.id, ActorModel.logical_uuid).where(
            ActorModel.project_id == project_id,
            ActorModel.workspace_id == workspace_id,
        )
    )
    actor_uuids = {
        int(actor_id): str(logical_uuid)
        for actor_id, logical_uuid in actor_rows.all()
    }
    valid_actor_ids = set(actor_uuids)

    feature_uuids = dict(
        (
            await session.execute(
                select(FeatureModel.id, FeatureModel.logical_uuid).where(
                    FeatureModel.project_id == project_id,
                    FeatureModel.workspace_id == workspace_id,
                )
            )
        ).all()
    )

    rule_rows = (
        await session.execute(
            select(DomainRuleModel).where(
                DomainRuleModel.project_id == project_id,
                DomainRuleModel.workspace_id == workspace_id,
            )
        )
    ).scalars().all()
    rules_by_uuid = {rule.logical_uuid: rule for rule in rule_rows}

    def rule_ref(ref: str, target_kind: str) -> dict:
        if ref not in rules_by_uuid:
            raise ValueError(
                f"invalid_{target_kind}_rule_reference: rule '{ref}' not found in reviewed domain rules"
            )
        return {"kind": "domain_rule", "logical_uuid": ref}

    # 默认转移唯一性与规则引用在写入前显式校验，保持既有生成语义的错误先于任何写入。
    for flow_payload in flows:
        for ref in set(flow_payload.get("rule_refs") or []):
            rule_ref(ref, "flow")
        default_sources = set()
        for step_payload in flow_payload.get("flow_steps", []):
            for ref in set(step_payload.get("rule_refs") or []):
                rule_ref(ref, "flow_step")
        for transition in flow_payload.get("transitions", []):
            for ref in set(transition.get("rule_refs") or []):
                rule_ref(ref, "flow_transition")
            if not bool(transition.get("is_default", False)):
                continue
            source = transition.get("source_step_number")
            if source in default_sources:
                raise ValueError(
                    f"duplicate_default_transition: Step {source} has multiple default transitions"
                )
            default_sources.add(source)

    business_objects_by_number = {}
    bo_refs: dict = {}
    new_bo_numbers: set = set()
    existing_attr_names: dict[int, set[str]] = {}
    for item in business_object_items:
        number = item["business_object_number"]
        object_id = item.get("object_id") or item.get("id")
        logical_uuid = item.get("logical_uuid")
        model = None
        if object_id is not None:
            model = await session.scalar(
                select(BusinessObjectModel).where(
                    BusinessObjectModel.project_id == project_id,
                    BusinessObjectModel.id == int(object_id),
                    BusinessObjectModel.workspace_id == workspace_id,
                )
            )
            if model is None:
                raise ValueError(f"business_object_not_found: id {object_id}")
        elif logical_uuid is not None:
            model = await session.scalar(
                select(BusinessObjectModel).where(
                    BusinessObjectModel.project_id == project_id,
                    BusinessObjectModel.logical_uuid == str(logical_uuid),
                    BusinessObjectModel.workspace_id == workspace_id,
                )
            )
            if model is None:
                raise ValueError(
                    f"business_object_not_found: logical_uuid {logical_uuid}"
                )
        business_objects_by_number[number] = model
        if model is None:
            new_bo_numbers.add(number)
            bo_refs[number] = {
                "kind": "business_object",
                "client_ref": f"business_object:{number}",
            }
            continue
        bo_refs[number] = {
            "kind": "business_object",
            "logical_uuid": model.logical_uuid,
        }
        attr_rows = await session.execute(
            select(BusinessObjectAttributeModel.name).where(
                BusinessObjectAttributeModel.business_object_id == model.id,
                BusinessObjectAttributeModel.workspace_id == workspace_id,
            )
        )
        existing_attr_names[int(model.id)] = set(attr_rows.scalars().all())

    operations: list[dict] = []
    for item in business_object_items:
        number = item["business_object_number"]
        if number not in new_bo_numbers:
            continue
        operations.append(
            {
                "op": "create",
                "kind": "business_object",
                "client_ref": f"business_object:{number}",
                "fields": {
                    "name": item["business_object_name"],
                    "description": item["business_object_description"],
                },
            }
        )

    for item in business_object_items:
        number = item["business_object_number"]
        model = business_objects_by_number[number]
        known_names = (
            set() if model is None else existing_attr_names.get(int(model.id), set())
        )
        for attribute in item.get("business_object_attributes", []):
            attr_name = attribute["business_object_attribute_name"]
            if attr_name in known_names:
                continue
            example_value = attribute.get("business_object_attribute_example", "")
            operations.append(
                {
                    "op": "create",
                    "kind": "business_object_attribute",
                    "fields": {
                        "name": attr_name,
                        "description": attribute[
                            "business_object_attribute_description"
                        ],
                        "data_type": attribute["business_object_attribute_type"],
                        "example": str("" if example_value is None else example_value),
                        "business_object": bo_refs[number],
                    },
                }
            )

    rule_link_specs: list[tuple[str, str, str]] = []
    for flow_index, flow_payload in enumerate(flows):
        flow_client_ref = f"flow:{flow_index}"
        feature_refs = []
        for feature_id in flow_payload.get("feature_ids", []):
            logical_uuid = feature_uuids.get(int(feature_id))
            if logical_uuid is None:
                raise ValueError(f"feature_not_found: id {feature_id}")
            feature_refs.append({"kind": "feature", "logical_uuid": logical_uuid})
        for ref in sorted(set(flow_payload.get("rule_refs") or [])):
            rule_link_specs.append((flow_client_ref, "flow", ref))
        operations.append(
            {
                "op": "create",
                "kind": "flow",
                "client_ref": flow_client_ref,
                "fields": {
                    "name": flow_payload["flow_name"],
                    "description": flow_payload["flow_description"],
                    "features": feature_refs,
                },
            }
        )
        valid_step_numbers = {
            step["step_number"] for step in flow_payload.get("flow_steps", [])
        }
        for step_payload in flow_payload.get("flow_steps", []):
            step_client_ref = (
                f"flow_step:{flow_index}:{step_payload['step_number']}"
            )
            for ref in sorted(set(step_payload.get("rule_refs") or [])):
                rule_link_specs.append((step_client_ref, "flow_step", ref))
            operations.append(
                {
                    "op": "create",
                    "kind": "flow_step",
                    "client_ref": step_client_ref,
                    "fields": {
                        "name": step_payload["step_name"],
                        "description": step_payload["step_description"],
                        "step_type": step_payload["step_type"],
                        "actors": [
                            {"kind": "actor", "logical_uuid": actor_uuids[actor_id]}
                            for actor_id in step_payload.get("actor_ids", [])
                            if actor_id in valid_actor_ids
                        ],
                        "inputs": [
                            bo_refs[number]
                            for number in step_payload.get(
                                "input_business_object_numbers", []
                            )
                        ],
                        "outputs": [
                            bo_refs[number]
                            for number in step_payload.get(
                                "output_business_object_numbers", []
                            )
                        ],
                        "flow": {"kind": "flow", "client_ref": flow_client_ref},
                    },
                }
            )
        for position, transition in enumerate(flow_payload.get("transitions", [])):
            source_number = transition.get("source_step_number")
            target_number = transition.get("target_step_number")
            if source_number not in valid_step_numbers or target_number not in valid_step_numbers:
                continue
            operations.append(
                {
                    "op": "create",
                    "kind": "flow_transition",
                    "fields": {
                        "flow": {"kind": "flow", "client_ref": flow_client_ref},
                        "source": {
                            "kind": "flow_step",
                            "client_ref": f"flow_step:{flow_index}:{source_number}",
                        },
                        "target": {
                            "kind": "flow_step",
                            "client_ref": f"flow_step:{flow_index}:{target_number}",
                        },
                        "label": transition.get("label") or "",
                        "condition_text": transition.get("condition_text") or "",
                        "is_default": bool(transition.get("is_default", False)),
                        "position": position,
                        "semantic_tags": list(transition.get("semantic_tags") or ()),
                        "rule_ids": [
                            rule_ref(ref, "flow_transition")
                            for ref in sorted(set(transition.get("rule_refs") or []))
                        ],
                        "origin": "ai_generated",
                        "confirmation_status": "confirmed",
                    },
                }
            )

    outcome = await apply_requirement_operations(
        session,
        project_id=project_id,
        workspace_id=workspace_id,
        operations=operations,
        confirmation_status="ai_assumption",
        # 生成流程转移在既有声明语义中即为 confirmed；这是受信内部来源，
        # 普通 CRUD、共享命令和外部候选仍不能写 confirmed。
        allow_confirmed_status=True,
    )

    link_operations = []
    for source_ref, target_kind, ref in rule_link_specs:
        link_operations.append(
            {
                "op": "create",
                "kind": "rule_link",
                "fields": {
                    "target_kind": target_kind,
                    "target_logical_uuid": outcome.refs[source_ref]["logical_uuid"],
                    "link_purpose": RuleLinkPurpose.APPLIES_TO.value,
                    "context_text": "",
                    "rule": rule_ref(ref, target_kind),
                },
            }
        )
    if link_operations:
        await apply_requirement_operations(
            session,
            project_id=project_id,
            workspace_id=workspace_id,
            operations=link_operations,
            confirmation_status="ai_assumption",
        )

    return {
        "project_id": project_id,
        "business_object_count": len(business_object_items),
        "flow_count": len(flows),
        "flow_step_count": sum(
            len(flow_payload.get("flow_steps", [])) for flow_payload in flows
        ),
        "message": "flows_created",
    }
