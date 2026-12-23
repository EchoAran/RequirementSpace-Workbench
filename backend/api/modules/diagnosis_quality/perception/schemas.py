from pydantic import Field

from backend.api.base_schema import CamelModel


class PerceptionSlotFillingDraftCreateRequest(CamelModel):
    project_id: str
    perception_job_id: int = Field(gt=0)


class PerceptionSlotFilledActorPreview(CamelModel):
    actor_name: str
    actor_description: str


class PerceptionSlotFilledFeaturePreview(CamelModel):
    temporary_feature_id: int
    feature_name: str
    feature_description: str
    parent_temporary_feature_id: int | None = None
    parent_feature_id: int | None = None


class PerceptionSlotFilledScenarioPreview(CamelModel):
    feature_id: int
    feature_name: str
    actor_id: int
    actor_name: str
    scenario_name: str
    scenario_content: str


class PerceptionSlotFilledAcceptanceCriteriaPreview(CamelModel):
    scenario_id: int
    scenario_name: str
    acceptance_criteria: list[str]


class PerceptionSlotFilledBusinessObjectAttributePreview(CamelModel):
    business_object_attribute_name: str
    business_object_attribute_description: str
    business_object_attribute_type: str
    business_object_attribute_example: str


class PerceptionSlotFilledBusinessObjectPreview(CamelModel):
    business_object_id: int
    business_object_name: str
    business_object_description: str
    is_existing: bool = False
    business_object_attributes: list[
        PerceptionSlotFilledBusinessObjectAttributePreview
    ] = []


class PerceptionSlotFilledFlowStepPreview(CamelModel):
    step_number: str | None = None
    step_name: str
    step_description: str
    step_type: str
    actor_names: list[str] = []
    input_business_object_names: list[str] = []
    output_business_object_names: list[str] = []


class PerceptionSlotFilledFlowTransitionPreview(CamelModel):
    source_step_number: str | None = None
    target_step_number: str | None = None
    source_step_name: str = ''
    target_step_name: str = ''
    label: str = ''
    condition_text: str = ''
    is_default: bool = False
    position: int = 0
    semantic_tags: list[str] = []


class PerceptionSlotFilledFlowPreview(CamelModel):
    flow_name: str
    flow_description: str
    feature_ids: list[int] = []
    feature_names: list[str] = []
    flow_steps: list[PerceptionSlotFilledFlowStepPreview] = []
    transitions: list[PerceptionSlotFilledFlowTransitionPreview] = []


class PerceptionSlotFillingDraftResponse(CamelModel):
    draft_id: str
    project_id: str
    perception_job_id: int
    filler_kind: str
    # 草稿所属工作区分支（写入目标），供客户端绑定修订缓存。
    branch_name: str | None = None
    actors: list[PerceptionSlotFilledActorPreview] = []
    features: list[PerceptionSlotFilledFeaturePreview] = []
    scenarios: list[PerceptionSlotFilledScenarioPreview] = []
    scenario_acceptance_criteria: list[
        PerceptionSlotFilledAcceptanceCriteriaPreview
    ] = []
    business_objects: list[PerceptionSlotFilledBusinessObjectPreview] = []
    flows: list[PerceptionSlotFilledFlowPreview] = []


class PerceptionSlotFillingConfirmResponse(CamelModel):
    project_id: str
    filler_kind: str
    created_count: int = 0
    scenario_count: int = 0
    acceptance_criterion_count: int = 0
    business_object_count: int = 0
    flow_count: int = 0
    flow_step_count: int = 0
    message: str = "perception_slot_filled"


class PerceptionSlotFillingDraftDiscardResponse(CamelModel):
    draft_id: str
    message: str = "draft_discarded"
