from backend.api.base_schema import CamelModel
from backend.api.modules.preview_convergence.schemas.prototype import PrototypePreviewResponse


class PreviewShadowDraftResponse(CamelModel):
    source: str  # "real_project" | "shadow_project"
    draft_id: str | None = None
    status: str  # "generating" | "ready" | "failed" | "committed" | "discarded" | "stale"
    unready_gates: list[str] = []
    shadow_summary: dict[str, int] = {}
    prototype_preview: PrototypePreviewResponse | None = None
    shadow_snapshot_json: dict | None = None
    # 草稿所属工作区分支（写入目标），供客户端绑定修订缓存。
    branch_name: str | None = None
    error_message: str | None = None
    current_progress: int | None = None
    current_step_label: str | None = None


class PreviewShadowRegenerateRequest(CamelModel):
    user_feedback: str | None = None
