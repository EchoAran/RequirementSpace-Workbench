from backend.api.modules.requirements_core.actor.application.actor_generation_service import ActorGenerationService
from backend.api.modules.requirements_core.actor.application.actor_service import ActorService
from backend.api.modules.requirements_core.actor.application.choice_adapter import ActorGenerationChoiceAdapter
from backend.api.modules.requirements_core.actor.schemas import (
    ActorCreateRequest,
    ActorGenerationConfirmResponse,
    ActorUpdateRequest,
)
from backend.api.modules.requirements_core.application.generation_operations import (
    generation_payload_operations,
)
from backend.api.modules.requirements_core.application.operations import (
    OperationOutcome,
    RequirementOperation,
    RequirementRef,
    apply_requirement_operations,
    normalize_requirement_operations,
    preview_requirement_operations,
    stable_ref,
)
from backend.api.modules.requirements_core.application.patch_engine import GraphPatchEngine
from backend.api.modules.requirements_core.application.single_operations import (
    TYPED_SINGLE_ACTIONS,
    action_for_single_operation,
    execute_typed_single_operation,
    resolve_typed_single_target,
    typed_single_contract,
)
from backend.api.modules.requirements_core.business_object.application.business_object_service import (
    BusinessObjectService,
)
from backend.api.modules.requirements_core.business_object.schemas import (
    BOAttributeCreateRequest,
    BOAttributeResponse,
    BOAttributeUpdateRequest,
    BOCreateRequest,
    BOResponse,
    BOUpdateRequest,
    BusinessObjectAttributeCreateRequest,
    BusinessObjectAttributeResponse,
    BusinessObjectAttributeUpdateRequest,
    BusinessObjectCreateRequest,
    BusinessObjectResponse,
    BusinessObjectUpdateRequest,
)
from backend.api.modules.requirements_core.domain_rule.public import (
    DomainRuleCreateRequest,
    DomainRuleListResponse,
    DomainRuleModel,
    DomainRuleResponse,
    DomainRuleService,
    DomainRuleUpdateRequest,
    RuleGenerationChoiceAdapter,
    RuleGenerationService,
    RuleLinkCreateRequest,
    RuleLinkModel,
    RuleLinkPurpose,
    RuleLinkResponse,
    RuleOrigin,
)
from backend.api.modules.requirements_core.feature.application.choice_adapter import FeatureGenerationChoiceAdapter
from backend.api.modules.requirements_core.feature.application.feature_generation_service import (
    FeatureGenerationService,
)
from backend.api.modules.requirements_core.feature.application.feature_service import FeatureService
from backend.api.modules.requirements_core.feature.schemas import (
    FeatureCreateRequest,
    FeatureGenerationConfirmResponse,
    FeatureUpdateRequest,
)
from backend.api.modules.requirements_core.flow.application.choice_adapter import FlowGenerationChoiceAdapter
from backend.api.modules.requirements_core.flow.application.flow_generation_service import FlowGenerationService
from backend.api.modules.requirements_core.flow.application.flow_object_usage_service import (
    FlowObjectUsageService,
)
from backend.api.modules.requirements_core.flow.application.flow_transition_service import (
    FlowTransitionService,
)
from backend.api.modules.requirements_core.flow.application.path_projection_service import (
    PathProjectionService,
)
from backend.api.modules.requirements_core.flow.application.flow_service import FlowService
from backend.api.modules.requirements_core.flow.schemas import (
    FlowCreateRequest,
    FlowGenerationConfirmResponse,
    FlowUpdateRequest,
)
from backend.api.modules.requirements_core.flow_refinement.public import (
    FlowRefinementChoiceAdapter,
    FlowRefinementService,
)
from backend.api.modules.requirements_core.node_status.application.commands import (
    BatchNodeStatusResult,
    NodeStatusCommands,
    NodeStatusResult,
)
from backend.api.modules.requirements_core.node_status.application.confirmation_service import (
    BatchUpdateNodeStatusCommand,
    UpdateNodeStatusCommand,
)
from backend.api.modules.requirements_core.ports import (
    get_notifier,
)
from backend.api.modules.requirements_core.scenario.application.ac_choice_adapter import (
    AcceptanceCriteriaGenerationChoiceAdapter,
)
from backend.api.modules.requirements_core.scenario.application.acceptance_criteria_generation_service import (
    AcceptanceCriteriaGenerationService,
)
from backend.api.modules.requirements_core.scenario.application.choice_adapter import ScenarioGenerationChoiceAdapter
from backend.api.modules.requirements_core.scenario.application.scenario_generation_service import (
    ScenarioGenerationService,
)
from backend.api.modules.requirements_core.scenario.application.scenario_service import ScenarioService
from backend.api.modules.requirements_core.scenario.schemas import (
    AcceptanceCriteriaGenerationConfirmResponse,
    AcceptanceCriterionCreateRequest,
    AcceptanceCriterionResponse,
    AcceptanceCriterionUpdateRequest,
    ACCreateRequest,
    ACResponse,
    ACUpdateRequest,
    ScenarioGenerationConfirmResponse,
)
from backend.api.modules.requirements_core.scope.application.choice_adapter import ScopeGenerationChoiceAdapter
from backend.api.modules.requirements_core.scope.application.draft_commands import (
    ScopeDraftAccess,
    ScopeDraftCreateAccess,
    authorize_scope_draft_access,
    authorize_scope_draft_create,
    confirm_scope_draft,
    create_scope_draft,
    discard_scope_draft,
    regenerate_scope_draft,
)
from backend.api.modules.requirements_core.scope.application.scope_service import ScopeService  # noqa: F401
from backend.api.modules.requirements_core.scope.application.scope_generation_service import (
    ScopeGenerationInput,
    ScopeGenerationService,
)
from backend.api.modules.requirements_core.scope.schemas import (
    ScopeGenerationConfirmResponse,
)


async def generate_inline_acceptance_criteria(
    *,
    scenario_name: str,
    scenario_content: str,
    actor_name: str = "",
    actor_description: str = "",
    feature_name: str = "",
    feature_description: str = "",
    user_requirements: str = "",
    user_feedback: str | None = None,
) -> list[str]:
    """公开应用入口：结构化场景直接生成验收建议，与工作区共用生成核心。"""
    return await AcceptanceCriteriaGenerationService().generate_inline_acceptance_criteria(
        scenario_name=scenario_name,
        scenario_content=scenario_content,
        actor_name=actor_name,
        actor_description=actor_description,
        feature_name=feature_name,
        feature_description=feature_description,
        user_requirements=user_requirements,
        user_feedback=user_feedback,
    )


async def resolve_typed_single_action(session, action: str, actor_user_id: int, inputs):
    """公开应用入口：解析类型化单项动作并完成当前授权。"""
    return await resolve_typed_single_target(session, action, actor_user_id, inputs)
__all__ = [
    "ACCreateRequest",
    "ACResponse",
    "ACUpdateRequest",
    "AcceptanceCriteriaGenerationChoiceAdapter",
    "AcceptanceCriteriaGenerationConfirmResponse",
    "AcceptanceCriteriaGenerationService",
    "AcceptanceCriterionCreateRequest",
    "AcceptanceCriterionResponse",
    "AcceptanceCriterionUpdateRequest",
    "ActorCreateRequest",
    "ActorGenerationConfirmResponse",
    "ActorGenerationChoiceAdapter",
    "ActorGenerationService",
    "ActorService",
    "ActorUpdateRequest",
    "BOAttributeCreateRequest",
    "BOAttributeResponse",
    "BOAttributeUpdateRequest",
    "BOCreateRequest",
    "BOResponse",
    "BOUpdateRequest",
    "BatchNodeStatusResult",
    "BatchUpdateNodeStatusCommand",
    "BusinessObjectAttributeCreateRequest",
    "BusinessObjectAttributeResponse",
    "BusinessObjectAttributeUpdateRequest",
    "BusinessObjectCreateRequest",
    "BusinessObjectResponse",
    "BusinessObjectService",
    "BusinessObjectUpdateRequest",
    "DomainRuleCreateRequest",
    "DomainRuleListResponse",
    "DomainRuleModel",
    "DomainRuleResponse",
    "DomainRuleService",
    "DomainRuleUpdateRequest",
    "FeatureCreateRequest",
    "FeatureGenerationConfirmResponse",
    "FeatureGenerationChoiceAdapter",
    "FeatureGenerationService",
    "FeatureService",
    "FeatureUpdateRequest",
    "FlowCreateRequest",
    "FlowGenerationConfirmResponse",
    "FlowGenerationChoiceAdapter",
    "FlowGenerationService",
    "FlowObjectUsageService",
    "FlowRefinementChoiceAdapter",
    "FlowRefinementService",
    "FlowService",
    "FlowTransitionService",
    "FlowUpdateRequest",
    "GraphPatchEngine",
    "NodeStatusCommands",
    "NodeStatusResult",
    "OperationOutcome",
    "PathProjectionService",
    "RequirementOperation",
    "RequirementRef",
    "RuleGenerationChoiceAdapter",
    "RuleGenerationService",
    "RuleLinkCreateRequest",
    "RuleLinkModel",
    "RuleLinkPurpose",
    "RuleLinkResponse",
    "RuleOrigin",
    "ScenarioGenerationChoiceAdapter",
    "ScenarioGenerationConfirmResponse",
    "ScenarioGenerationService",
    "ScenarioService",
    "ScopeGenerationChoiceAdapter",
    "ScopeGenerationConfirmResponse",
    "ScopeGenerationInput",
    "ScopeGenerationService",
    "UpdateNodeStatusCommand",
    "TYPED_SINGLE_ACTIONS",
    "action_for_single_operation",
    "apply_requirement_operations",
    "execute_typed_single_operation",
    "generate_inline_acceptance_criteria",
    "generation_payload_operations",
    "get_notifier",
    "normalize_requirement_operations",
    "preview_requirement_operations",
    "resolve_typed_single_action",
    "resolve_typed_single_target",
    "stable_ref",
    "typed_single_contract",
]
