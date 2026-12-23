"""项目初始化的共享响应合同：空白建项、引导建项与创建前候选共用同一结果形态。"""

from backend.api.base_schema import CamelModel


class ProjectProvisionResponse(CamelModel):
    project_id: str
    project_name: str
    project_description: str
    main_branch_id: str
    initial_commit_id: str
    editable_branch_id: str
    editable_branch_name: str
    model_revision: int
    activity_cursor: str | None = None
    view_links: dict[str, str] = {}
    message: str = "project_created"
