from backend.core.notifier import get_notifier, set_notifier

# 需求内容操作执行器的冷导入端口：非 HTTP 调用方（如共享候选入口）经由这里取得执行链，
# 不反向依赖 requirements_core 的聚合 public 门面及其路由导出。
from backend.api.modules.requirements_core.application.operations import (
    apply_requirement_operations,
    normalize_requirement_operations,
    preview_requirement_operations,
)

__all__ = [
    "apply_requirement_operations",
    "get_notifier",
    "normalize_requirement_operations",
    "preview_requirement_operations",
    "set_notifier",
]


_feature_generation_service = None
_scope_generation_service = None
_flow_generation_service = None


def get_feature_generation_service():
    if _feature_generation_service is None:
        raise RuntimeError("FeatureGenerationService has not been registered! Please call set_feature_generation_service() at startup.")
    return _feature_generation_service


def set_feature_generation_service(service) -> None:
    global _feature_generation_service
    _feature_generation_service = service


def get_scope_generation_service():
    if _scope_generation_service is None:
        raise RuntimeError("ScopeGenerationService has not been registered! Please call set_scope_generation_service() at startup.")
    return _scope_generation_service


def set_scope_generation_service(service) -> None:
    global _scope_generation_service
    _scope_generation_service = service


def get_flow_generation_service():
    if _flow_generation_service is None:
        raise RuntimeError("FlowGenerationService has not been registered! Please call set_flow_generation_service() at startup.")
    return _flow_generation_service


def set_flow_generation_service(service) -> None:
    global _flow_generation_service
    _flow_generation_service = service


_actor_generation_service = None
_scenario_generation_service = None
_acceptance_criteria_generation_service = None


def get_actor_generation_service():
    if _actor_generation_service is None:
        raise RuntimeError("ActorGenerationService has not been registered! Please call set_actor_generation_service() at startup.")
    return _actor_generation_service


def set_actor_generation_service(service) -> None:
    global _actor_generation_service
    _actor_generation_service = service


def get_scenario_generation_service():
    if _scenario_generation_service is None:
        raise RuntimeError("ScenarioGenerationService has not been registered! Please call set_scenario_generation_service() at startup.")
    return _scenario_generation_service


def set_scenario_generation_service(service) -> None:
    global _scenario_generation_service
    _scenario_generation_service = service


def get_acceptance_criteria_generation_service():
    if _acceptance_criteria_generation_service is None:
        raise RuntimeError("AcceptanceCriteriaGenerationService has not been registered! Please call set_acceptance_criteria_generation_service() at startup.")
    return _acceptance_criteria_generation_service


def set_acceptance_criteria_generation_service(service) -> None:
    global _acceptance_criteria_generation_service
    _acceptance_criteria_generation_service = service


_rule_generation_service = None


def get_rule_generation_service():
    if _rule_generation_service is None:
        raise RuntimeError(
            "RuleGenerationService has not been registered! Please call set_rule_generation_service() at startup."
        )
    return _rule_generation_service


def set_rule_generation_service(service) -> None:
    global _rule_generation_service
    _rule_generation_service = service


_flow_refinement_service = None


def get_flow_refinement_service():
    if _flow_refinement_service is None:
        raise RuntimeError(
            "FlowRefinementService has not been registered! Please call set_flow_refinement_service() at startup."
        )
    return _flow_refinement_service


def set_flow_refinement_service(service) -> None:
    global _flow_refinement_service
    _flow_refinement_service = service
