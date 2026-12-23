"""协作模块对外稳定入口。

跨模块（含 backend.application）只从这里导入任务与工作区解析能力，不直接依赖内部实现。
"""
from backend.api.modules.collaboration.application.confirmation_binding import (
    invalidate_stale_confirmations,
    invalidate_stale_open_tasks,
    mark_needs_confirmation_and_invalidate,
    record_direct_confirmation,
)
from backend.api.modules.collaboration.application.notification_service import NotificationService  # noqa: F401
from backend.api.modules.collaboration.application.task_creation_helpers import (
    confirm_task_targets,
    normalize_batch_task_create_payload,
    normalize_task_create_payload,
    normalize_task_decision_payload,
    resolve_node_workspace,
    resolve_task_workspace,
    task_node_refs,
)
from backend.api.modules.collaboration.application.task_read_service import (
    build_task_response,
    list_account_tasks,
    list_project_tasks,
)
from backend.api.modules.collaboration.schemas.tasks import TaskResponse
from backend.api.modules.collaboration.application.confirmation_basis_query import (
    load_confirmation_basis,
)
from backend.api.modules.collaboration.application.confirmation_summary_query import (
    load_confirmation_summary,
)
from backend.api.modules.collaboration.application.task_service import (
    TaskReference,
    TaskService,
)
from backend.api.modules.collaboration.application.task_commands import (
    create_confirmation_task_command,
    create_confirmation_tasks_batch_command,
)

__all__ = [
    "TaskService",
    "TaskReference",
    "TaskResponse",
    "build_task_response",
    "create_confirmation_task_command",
    "create_confirmation_tasks_batch_command",
    "confirm_task_targets",
    "invalidate_stale_confirmations",
    "invalidate_stale_open_tasks",
    "list_account_tasks",
    "list_project_tasks",
    "load_confirmation_basis",
    "load_confirmation_summary",
    "mark_needs_confirmation_and_invalidate",
    "normalize_batch_task_create_payload",
    "normalize_task_create_payload",
    "normalize_task_decision_payload",
    "record_direct_confirmation",
    "resolve_node_workspace",
    "resolve_task_workspace",
    "task_node_refs",
]
