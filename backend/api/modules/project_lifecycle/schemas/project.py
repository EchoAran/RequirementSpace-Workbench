from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field

from backend.api.base_schema import CamelModel
from backend.api.modules.decision_workflow.public import ChoiceGroupResponse
from backend.api.modules.diagnosis_quality.public import FindingResponse


class ConfirmationStatusEnum(StrEnum):
    ai_assumption = "ai_assumption"
    needs_confirmation = "needs_confirmation"
    confirmed = "confirmed"

class ProjectListItemResponse(CamelModel):
    id: str
    project_id: str
    name: str
    idea: str
    description: str
    updated_at: datetime
    status_code: str
    status: str
    issue_count: int
    node_count: int
    membership_role: str
    owner_user_id: int
    member_count: int

class ProjectDeleteResponse(CamelModel):
    project_id: str
    message: str = "project_deleted"


class PerceptionSlotDeleteResponse(CamelModel):
    project_id: str
    message: str = "perception_slot_deleted"

class ProjectUpdateRequest(CamelModel):
    name: str
    description: str

class ProjectUpdateResponse(CamelModel):
    project_id: str
    name: str
    description: str
    message: str = "project_updated"

# ----------------- Aggregated requirement space details -----------------

class PerceptionSlotDetail(CamelModel):
    kind: str = "perception_slot"
    perception_slot_id: int
    perception_kind: str
    perception_description: str
    stage: str | None = None

class ActorDetail(CamelModel):
    kind: str = "actor"
    logical_uuid: str | None = None
    actor_id: int
    actor_name: str
    actor_description: str
    confirmation_status: str | None = None
    updated_at: datetime

class ScopeDetail(CamelModel):
    kind: str = "scope"
    logical_uuid: str | None = None
    scope_id: int
    scope_status: str
    reason: str
    positive_summary: str | None = None
    negative_summary: str | None = None
    positive_picture_base64: str | None = None
    negative_picture_base64: str | None = None
    kano_category: str | None = None
    kano_category_name: str | None = None
    confirmation_status: str | None = None
    updated_at: datetime

class AcceptanceCriterionDetail(CamelModel):
    kind: str = "acceptance_criterion"
    logical_uuid: str | None = None
    criterion_id: int
    criterion_content: str
    confirmation_status: str | None = None
    updated_at: datetime

class ScenarioDetail(CamelModel):
    kind: str = "scenario"
    logical_uuid: str | None = None
    scenario_id: int
    scenario_name: str
    scenario_content: str
    feature_id: int
    actor_id: int
    acceptance_criteria: list[AcceptanceCriterionDetail] = []
    confirmation_status: str | None = None
    updated_at: datetime

class FeatureDetail(CamelModel):
    kind: str = "feature"
    logical_uuid: str | None = None
    feature_id: int
    feature_name: str
    feature_description: str
    actor_ids: list[int] = []
    parent_id: int | None = None
    children_ids: list[int] = []
    scenarios: list[ScenarioDetail] = []
    scope: ScopeDetail | None = None
    confirmation_status: str | None = None
    updated_at: datetime

class BusinessObjectAttributeDetail(CamelModel):
    kind: str = "business_object_attribute"
    logical_uuid: str | None = None
    business_object_attribute_id: int
    business_object_attribute_name: str
    business_object_attribute_description: str
    business_object_attribute_type: str
    business_object_attribute_example: str
    confirmation_status: str | None = None
    updated_at: datetime

class BusinessObjectDetail(CamelModel):
    kind: str = "business_object"
    logical_uuid: str | None = None
    business_object_id: int
    business_object_name: str
    business_object_description: str
    business_object_attributes: list[BusinessObjectAttributeDetail] = []
    confirmation_status: str | None = None
    updated_at: datetime

class FlowStepDetail(CamelModel):
    kind: str = "flow_step"
    logical_uuid: str | None = None
    step_id: int
    step_name: str
    step_description: str
    step_type: str
    position: int
    actor_ids: list[int] = []
    input_business_object_ids: list[int] = []
    output_business_object_ids: list[int] = []
    confirmation_status: str | None = None
    updated_at: datetime

class FlowTransitionDetail(CamelModel):
    kind: str = "flow_transition"
    logical_uuid: str | None = None
    transition_id: int
    source_step_id: int
    target_step_id: int
    label: str = ""
    condition_text: str = ""
    is_default: bool = False
    position: int = 0
    semantic_tags: list[str] = []
    rule_ids: list[int] = Field(default_factory=list)
    origin: str = "manual"
    confirmation_status: str | None = None
    updated_at: datetime | None = None

class FlowDetail(CamelModel):
    kind: str = "flow"
    logical_uuid: str | None = None
    flow_id: int
    flow_name: str
    flow_description: str
    feature_ids: list[int] = []
    flow_steps: list[FlowStepDetail] = []
    transitions: list[FlowTransitionDetail] = []
    confirmation_status: str | None = None
    updated_at: datetime

class RuleLinkDetail(CamelModel):
    id: int
    logical_uuid: str
    rule_id: int
    target_kind: str
    target_logical_uuid: str
    link_purpose: str = "applies_to"
    context_text: str = ""
    created_at: datetime
    updated_at: datetime

class DomainRuleDetail(CamelModel):
    kind: str = "domain_rule"
    logical_uuid: str | None = None
    rule_id: int
    id: int
    parent_rule_id: int | None = None
    title: str
    statement: str
    origin: str = "manual"
    confirmation_status: str = "needs_confirmation"
    links: list[RuleLinkDetail] = []
    child_rule_ids: list[int] = []
    created_at: datetime
    updated_at: datetime

class UnresolvedGateResponse(CamelModel):
    finding_id: str
    title: str
    description: str
    stage: str
    code: str

class ProjectDetailResponse(CamelModel):
    kind: str = "requirement_space"
    project_id: str
    project_name: str
    project_description: str
    user_requirements: str
    perception_slot: PerceptionSlotDetail | None = None
    actors: list[ActorDetail] = []
    features: list[FeatureDetail] = []
    business_objects: list[BusinessObjectDetail] = []
    flows: list[FlowDetail] = []
    domain_rules: list[DomainRuleDetail] = []
    kano_status: str = "missing"
    unlocked_stages: list[str] = []
    unresolved_gates: list[UnresolvedGateResponse] = []
    status_code: str = "not_started"
    status: str = ""
    issue_count: int = 0
    current_user_role: str | None = None
    members_summary: list[dict] | None = None

class ScopeImpactPreviewRequest(CamelModel):
    feature_id: int
    next_status: str

class ScopeImpactPreviewResponse(CamelModel):
    affected_scenarios: list[str] = []
    affected_flows: list[str] = []
    affected_business_objects: list[str] = []
    summary: str

class StageTransitionRequest(CamelModel):
    action: Literal["enter_how", "enter_scope", "enter_preview"]
    force: bool = False

class StageTransitionResponse(CamelModel):
    status: Literal["unlocked", "blocked"]
    action: str
    unlocked_stage: str | None
    target_route: str | None
    unlocked_stages: list[str]
    blocking_findings: list[FindingResponse]


# ----------------- StageProgress schemas (P3) -----------------

class FailedCheckTarget(CamelModel):
    type: str
    id: str
    name: str
    parent_type: str | None = None
    parent_id: str | None = None

class FailedCheck(CamelModel):
    code: str
    message: str
    targets: list[FailedCheckTarget] = []

class AnalysisStatus(CamelModel):
    status: Literal["idle", "running", "ready", "failed"]
    job_id: int | None = None
    started_at: str | None = None
    message: str | None = None

class StageNextAction(CamelModel):
    kind: Literal["stage_transition", "navigate", "wait", "open_gate_findings", "none"]
    transition_action: str | None = None
    route: str | None = None
    label: str

class StageProgressItem(CamelModel):
    stage: str
    status_code: Literal[
        "not_started",
        "incomplete",
        "blocked",
        "analysis_running",
        "ready_to_advance",
        "unlocked_not_started",
        "in_progress",
        "ready",
        "locked",
    ]
    status_label: str
    content_complete: bool
    unlocked: bool
    transition_available: bool
    next_action: StageNextAction
    failed_checks: list[FailedCheck] = []
    blocking_findings: list[FindingResponse] = []
    analysis_status: AnalysisStatus = AnalysisStatus(status="idle")

class StageProgressResponse(CamelModel):
    project_id: str
    stages: list[StageProgressItem]


# ----------------- Unified Workspace Hydration (Acceleration) -----------------

class FindingsByView(CamelModel):
    issues: list[FindingResponse] = []
    next_action: list[FindingResponse] = []
    gate: list[FindingResponse] = []
    health: list[FindingResponse] = []

class ActivityEventResponse(CamelModel):
    sequence: int
    cursor: str
    event_type: str
    actor_user_id: int | None = None
    resource_refs: list[dict] = []
    requires_projection: bool = False
    audit_log_id: int | None = None
    receipt_id: int | None = None
    created_at: str


class ActivityFeedResponse(CamelModel):
    events: list[ActivityEventResponse]
    next_cursor: str
    model_revision: int


class WorkspaceHydrationResponse(CamelModel):
    project_id: str
    project_detail: ProjectDetailResponse | None = None
    backend_findings: list[FindingResponse] = []
    findings_by_view: FindingsByView = FindingsByView()
    choice_groups: list[ChoiceGroupResponse] = []
    stage_progress: StageProgressResponse | None = None
    model_revision: int
    head_commit_public_id: str | None = None
    activity_cursor: str
