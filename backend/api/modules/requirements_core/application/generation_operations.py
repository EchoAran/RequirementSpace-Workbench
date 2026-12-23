"""生成结果的类型化操作编译。

生成草稿、创建型候选与外部候选共用同一份操作合同：这里只把各生成载荷声明的
``append`` / ``replace`` / ``merge`` 语义编译成类型化操作，落库仍由
:func:`apply_requirement_operations` 在调用方事务内完成。
"""

from __future__ import annotations

from typing import Any

CREATE = "create"
DELETE = "delete"

ACTOR_OVERWRITE = "overwrite"
ACTOR_APPEND = "append"
RULE_MERGE = "merge"


def _actor_create(item: dict) -> dict:
    return {
        "op": CREATE,
        "kind": "actor",
        "fields": {
            "name": item["actor_name"],
            "description": item.get("actor_description", ""),
        },
    }


def actor_draft_operations(
    draft: dict,
    *,
    existing_logical_uuids: list[str] | None = None,
    behavior: str = ACTOR_APPEND,
) -> list[dict]:
    """参与者草稿：append 只追加，overwrite 先删除目标工作区已有参与者。"""
    operations: list[dict] = []
    if behavior == ACTOR_OVERWRITE:
        for logical_uuid in existing_logical_uuids or ():
            operations.append(
                {
                    "op": DELETE,
                    "kind": "actor",
                    "ref": {"kind": "actor", "logical_uuid": logical_uuid},
                }
            )
    for item in draft.get("actors") or ():
        operations.append(_actor_create(item))
    return operations


def _parent_feature_number(feature_number: str) -> str | None:
    if "-" not in feature_number:
        return None
    return feature_number.rsplit("-", 1)[0]


def feature_draft_operations(draft: dict) -> list[dict]:
    """功能树草稿：按编号建立父子关系与参与者关联，父功能先于子功能创建。"""
    features = list(draft.get("features") or ())
    ordered = sorted(features, key=lambda item: str(item["feature_number"]).count("-"))
    operations: list[dict] = []
    for feature in ordered:
        fields: dict[str, Any] = {
            "name": feature["feature_name"],
            "description": feature.get("feature_description", ""),
        }
        parent_number = _parent_feature_number(str(feature["feature_number"]))
        if parent_number is not None:
            fields["parent"] = {"kind": "feature", "client_ref": f"feature:{parent_number}"}
        actor_numbers = feature.get("actor_numbers") or ()
        if actor_numbers:
            fields["actors"] = [
                {"kind": "actor", "client_ref": f"actor:{actor_number}"}
                for actor_number in actor_numbers
            ]
        operations.append(
            {
                "op": CREATE,
                "kind": "feature",
                "client_ref": f"feature:{feature['feature_number']}",
                "fields": fields,
            }
        )
    return operations


def creation_payload_operations(payload: dict) -> list[dict]:
    """创建型候选：参与者与功能树一次提交，功能按编号引用本批参与者。"""
    operations: list[dict] = []
    for actor in payload.get("actors") or ():
        operations.append(
            {
                "op": CREATE,
                "kind": "actor",
                "client_ref": f"actor:{actor['actor_number']}",
                "fields": {
                    "name": actor["actor_name"],
                    "description": actor.get("actor_description", ""),
                },
            }
        )
    operations.extend(feature_draft_operations({"features": payload.get("features") or []}))
    return operations


def generation_payload_operations(payload: dict) -> list[dict]:
    """创建型候选（含建项初始化）使用的中立编译入口。"""
    return creation_payload_operations(payload)


def rule_draft_operations(draft: dict, *, canonicalize_links) -> list[dict]:
    """规则草稿的 merge 语义：新增规则与来源关联，既有规则保持不动。"""
    operations: list[dict] = []
    for rule in draft.get("rules") or ():
        fields: dict[str, Any] = {
            "title": str(rule["title"]).strip(),
            "statement": str(rule["statement"]).strip(),
            "origin": rule.get("origin") or "ai_generated",
            "confirmation_status": rule.get("confirmation_status") or "ai_assumption",
        }
        temp_id = rule.get("temp_id")
        parent_ref = rule.get("parent_rule_ref")
        if parent_ref:
            if parent_ref in {item.get("temp_id") for item in draft.get("rules") or ()}:
                fields["parent_rule"] = {
                    "kind": "domain_rule",
                    "client_ref": f"rule:{parent_ref}",
                }
            else:
                fields["parent_rule"] = {
                    "kind": "domain_rule",
                    "logical_uuid": parent_ref,
                }
        operations.append(
            {
                "op": CREATE,
                "kind": "domain_rule",
                "client_ref": f"rule:{temp_id}",
                "fields": fields,
            }
        )
        for link in canonicalize_links(rule.get("source_links", [])):
            operations.append(
                {
                    "op": CREATE,
                    "kind": "rule_link",
                    "fields": {
                        "rule": {"kind": "domain_rule", "client_ref": f"rule:{temp_id}"},
                        "target_kind": link["target_kind"],
                        "target_logical_uuid": link["target_logical_uuid"],
                        "link_purpose": "source",
                        "context_text": link.get("context_text", ""),
                    },
                }
            )
    return operations
