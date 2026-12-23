"""Read helpers for confirmation basis records shared by HTTP and MCP."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy import select

from backend.database.model import (
    BranchWorkspaceModel,
    CollaborationTaskModel,
    ConfirmationBindingModel,
    RequirementBranchModel,
)


async def load_confirmation_basis(
    session, *, project_id: int, workspace_id: int
) -> list[dict]:
    branch_name = await session.scalar(
        select(RequirementBranchModel.name)
        .join(
            BranchWorkspaceModel,
            BranchWorkspaceModel.branch_id == RequirementBranchModel.id,
        )
        .where(BranchWorkspaceModel.id == workspace_id)
    )
    rows = (
        await session.execute(
            sa.select(ConfirmationBindingModel, CollaborationTaskModel)
            .join(
                CollaborationTaskModel,
                CollaborationTaskModel.id == ConfirmationBindingModel.task_id,
            )
            .where(
                ConfirmationBindingModel.project_id == project_id,
                ConfirmationBindingModel.workspace_id == workspace_id,
            )
            .order_by(
                ConfirmationBindingModel.kind,
                ConfirmationBindingModel.logical_uuid,
            )
        )
    ).all()
    return [
        {
            "kind": binding.kind,
            "logicalUuid": binding.logical_uuid,
            "contentHash": binding.content_hash,
            "taskId": task.id,
            "taskRef": task.stable_public_ref,
            "workspaceBranch": branch_name,
            "decisionSource": task.decision_source,
            "completedByUserId": task.completed_by_user_id,
            "completedAt": task.completed_at,
        }
        for binding, task in rows
    ]
