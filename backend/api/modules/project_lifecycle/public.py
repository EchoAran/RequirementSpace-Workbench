from backend.api.base_schema import DraftRegenerateRequest
from backend.api.modules.project_lifecycle.application.creation_choice_service import (
    ProjectCreationChoiceAdapter,
    ProjectCreationChoiceGroupService,
)
from backend.api.modules.project_lifecycle.application.creation_service import ProjectCreationService
from backend.api.modules.project_lifecycle.application.member_commands import (
    AddProjectMemberCommand,
    ProjectMemberCommands,
    ProjectMemberRemovalResult,
    ProjectMemberResult,
    RemoveProjectMemberCommand,
    UpdateProjectMemberCommand,
    build_project_member_response,
)
from backend.api.modules.project_lifecycle.application.members_service import (
    ProjectMemberService,
)
from backend.api.modules.project_lifecycle.application.interview_service import (
    ProjectInterviewService,
)
from backend.api.modules.project_lifecycle.application.project_service import ProjectService
from backend.api.modules.project_lifecycle.application.management_commands import (
    delete_perception_slot_command,
    transition_project_stage_command,
)
from backend.api.modules.project_lifecycle.application.provision_service import (
    ProjectProvisionService,
    ProvisionedProject,
    ProvisionProjectCommand,
    provision_result_payload,
)
from backend.api.modules.project_lifecycle.application.requirements_service import (
    ProjectRequirementsService,
)
from backend.api.modules.project_lifecycle.schemas.project import (
    ConfirmationStatusEnum,
    PerceptionSlotDeleteResponse,
    ProjectDetailResponse,
    ProjectDeleteResponse,
    ProjectUpdateResponse,
    StageTransitionRequest,
    StageTransitionResponse,
)
from backend.api.modules.project_lifecycle.schemas.capabilities import (
    InlineAcceptanceCriteriaRequest,
    InlineGenerationNode,
    InlineScenarioNode,
)
from backend.api.modules.project_lifecycle.schemas.provision import (
    ProjectProvisionResponse,
)
from backend.api.modules.project_lifecycle.schemas.members import (
    ProjectMemberResponse,
)
from backend.api.modules.project_lifecycle.schemas.audit import (
    UserRequirementsResponse,
)
from backend.api.modules.project_lifecycle.application.read_views import (
    build_project_json_export,
    build_project_json_export_for_member,
    build_shared_projection,
)

__all__ = [
    "AddProjectMemberCommand",
    "ConfirmationStatusEnum",
    "DraftRegenerateRequest",
    "InlineAcceptanceCriteriaRequest",
    "InlineGenerationNode",
    "InlineScenarioNode",
    "ProjectCreationChoiceAdapter",
    "ProjectCreationChoiceGroupService",
    "ProjectCreationService",
    "ProjectDetailResponse",
    "ProjectDeleteResponse",
    "ProjectUpdateResponse",
    "PerceptionSlotDeleteResponse",
    "ProjectMemberCommands",
    "ProjectMemberService",
    "ProjectMemberRemovalResult",
    "ProjectMemberResult",
    "ProjectMemberResponse",
    "ProjectInterviewService",
    "ProjectProvisionResponse",
    "ProjectProvisionService",
    "ProjectRequirementsService",
    "ProjectService",
    "delete_perception_slot_command",
    "ProvisionProjectCommand",
    "ProvisionedProject",
    "StageTransitionRequest",
    "StageTransitionResponse",
    "RemoveProjectMemberCommand",
    "UpdateProjectMemberCommand",
    "UserRequirementsResponse",
    "build_project_json_export",
    "build_project_json_export_for_member",
    "build_project_member_response",
    "build_shared_projection",
    "normalize_provision_payload",
    "provision_result_payload",
    "transition_project_stage_command",
]


def normalize_provision_payload(payload) -> dict:
    """建项命令的幂等摘要只包含它自己声明的输入字段。"""
    from pydantic import ValidationError

    from backend.api.modules.project_lifecycle.schemas.blank import (
        BlankProjectCreateRequest,
    )

    if not isinstance(payload, dict):
        return {}
    try:
        normalized = BlankProjectCreateRequest.model_validate(payload).model_dump(
            mode="json"
        )
    except ValidationError:
        return dict(payload)
    normalized["knowledge_refs"] = sorted(set(normalized.get("knowledge_refs") or []))
    return normalized
