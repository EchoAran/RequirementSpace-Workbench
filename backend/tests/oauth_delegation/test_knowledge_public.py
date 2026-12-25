"""A08 第二轮：知识公开应用合同（稳定引用、DTO、授权）。"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from backend.api.modules.project_knowledge.public import (
    KnowledgeApplicationService,
)
from backend.application.access import load_principal
from backend.application.context import DelegationScope, Principal
from backend.application.errors import ApplicationError
from backend.database.model import (
    KnowledgeDocumentModel,
    ProjectMemberModel,
    ProjectModel,
    UserModel,
)
from backend.tests.project_lifecycle.helpers import register
from backend.tests.generation_and_candidates.helpers import provision_workspace


async def _user_id(env, email: str) -> int:
    async with env.factory() as session:
        return int(
            await session.scalar(
                select(UserModel.id).where(UserModel.email == email)
            )
        )


def _delegation(*scopes: str, project_ids: set[str] | None = None) -> DelegationScope:
    return DelegationScope(
        connection_public_id="connection-public",
        client_id="client",
        resource="https://workbench.example.test/api",
        scopes=frozenset(scopes),
        project_access_mode="selected" if project_ids is not None else "all",
        project_ids=frozenset(project_ids or ()),
    )


@pytest.mark.asyncio
async def test_workspace_public_contract_checks_owner_and_scope(env):
    owner_client = env.make_client()
    other_client = env.make_client()
    await register(owner_client, "knowledge-owner@test.local")
    await register(other_client, "knowledge-other@test.local")
    owner_id = await _user_id(env, "knowledge-owner@test.local")
    other_id = await _user_id(env, "knowledge-other@test.local")

    async with env.factory() as session:
        owner = await load_principal(session, owner_id)
        other = await load_principal(session, other_id)
        workspace = await KnowledgeApplicationService.create_account_workspace(
            session, owner
        )
        assert workspace.public_id
        assert workspace.project_public_id is None

        uploaded = await KnowledgeApplicationService.upload_workspace_document(
            session,
            owner,
            workspace.public_id,
            filename="notes.txt",
            content_type="text/plain",
            content=b"public application contract",
        )
        assert uploaded.public_id
        assert uploaded.workspace_public_id == workspace.public_id
        assert uploaded.project_public_id is None
        assert uploaded.original_filename == "notes.txt"

        listed = await KnowledgeApplicationService.list_workspace_documents(
            session, owner, workspace.public_id
        )
        assert [item.public_id for item in listed] == [uploaded.public_id]

        with pytest.raises(ApplicationError) as foreign_read:
            await KnowledgeApplicationService.list_workspace_documents(
                session, other, workspace.public_id
            )
        assert foreign_read.value.status_code == 404

        with pytest.raises(ApplicationError) as foreign_write:
            await KnowledgeApplicationService.upload_workspace_document(
                session,
                other,
                workspace.public_id,
                filename="foreign.txt",
                content_type="text/plain",
                content=b"no",
            )
        assert foreign_write.value.status_code == 404

        read_only = Principal(
            user_id=owner_id, delegation=_delegation("knowledge:read")
        )
        with pytest.raises(ApplicationError) as insufficient:
            await KnowledgeApplicationService.upload_workspace_document(
                session,
                read_only,
                workspace.public_id,
                filename="denied.txt",
                content_type="text/plain",
                content=b"no",
            )
        assert insufficient.value.status_code == 403

        no_read = Principal(
            user_id=owner_id, delegation=_delegation("knowledge:write")
        )
        with pytest.raises(ApplicationError) as no_read_scope:
            await KnowledgeApplicationService.list_workspace_documents(
                session, no_read, workspace.public_id
            )
        assert no_read_scope.value.status_code == 403

        deleted = await KnowledgeApplicationService.delete_workspace_document(
            session, owner, workspace.public_id, uploaded.public_id
        )
        assert deleted == uploaded.public_id
        assert (
            await KnowledgeApplicationService.list_workspace_documents(
                session, owner, workspace.public_id
            )
            == []
        )


@pytest.mark.asyncio
async def test_project_public_contract_checks_member_role_and_scope(env):
    owner_client = env.make_client()
    viewer_client = env.make_client()
    await register(owner_client, "knowledge-project-owner@test.local")
    await register(viewer_client, "knowledge-project-viewer@test.local")
    owner_id = await _user_id(env, "knowledge-project-owner@test.local")
    viewer_id = await _user_id(env, "knowledge-project-viewer@test.local")
    workspace = await provision_workspace(
        owner_client, name="Knowledge public contract"
    )
    project_public_id = workspace["project_id"]

    async with env.factory() as session:
        project = await session.scalar(
            select(ProjectModel).where(
                ProjectModel.public_id == project_public_id
            )
        )
        session.add(
            ProjectMemberModel(
                project_id=project.id,
                user_id=viewer_id,
                role="viewer",
                status="active",
            )
        )
        await session.commit()

        owner = await load_principal(session, owner_id)
        viewer = await load_principal(session, viewer_id)

        uploaded = await KnowledgeApplicationService.upload_project_document(
            session,
            owner,
            project_public_id,
            filename="project.txt",
            content_type="text/plain",
            content=b"project knowledge",
        )
        assert uploaded.project_public_id == project_public_id
        assert uploaded.workspace_public_id is None

        listed = await KnowledgeApplicationService.list_project_documents(
            session, viewer, project_public_id
        )
        assert [item.public_id for item in listed] == [uploaded.public_id]

        with pytest.raises(ApplicationError) as viewer_write:
            await KnowledgeApplicationService.upload_project_document(
                session,
                viewer,
                project_public_id,
                filename="viewer.txt",
                content_type="text/plain",
                content=b"no",
            )
        assert viewer_write.value.status_code == 403

        with pytest.raises(ApplicationError) as viewer_patch:
            await KnowledgeApplicationService.set_project_document_ai_enabled(
                session,
                viewer,
                project_public_id,
                uploaded.public_id,
                False,
            )
        assert viewer_patch.value.status_code == 403

        read_only = Principal(
            user_id=owner_id, delegation=_delegation("knowledge:read")
        )
        with pytest.raises(ApplicationError) as delegated_write:
            await KnowledgeApplicationService.upload_project_document(
                session,
                read_only,
                project_public_id,
                filename="delegated.txt",
                content_type="text/plain",
                content=b"no",
            )
        assert delegated_write.value.status_code == 403

        patched = await KnowledgeApplicationService.set_project_document_ai_enabled(
            session,
            owner,
            project_public_id,
            uploaded.public_id,
            False,
        )
        assert patched.ai_enabled is False

        deleted = await KnowledgeApplicationService.delete_project_document(
            session, owner, project_public_id, uploaded.public_id
        )
        assert deleted == uploaded.public_id


@pytest.mark.asyncio
async def test_public_principal_enforces_selected_project_restriction(env):
    owner_client = env.make_client()
    await register(owner_client, "knowledge-selected-owner@test.local")
    owner_id = await _user_id(env, "knowledge-selected-owner@test.local")
    selected = await provision_workspace(owner_client, name="Selected knowledge")
    unselected = await provision_workspace(owner_client, name="Unselected knowledge")

    async with env.factory() as session:
        principal = Principal(
            user_id=owner_id,
            delegation=_delegation(
                "knowledge:read",
                "knowledge:write",
                project_ids={selected["project_id"]},
            ),
        )
        assert (
            await KnowledgeApplicationService.list_project_documents(
                session, principal, selected["project_id"]
            )
            == []
        )
        with pytest.raises(ApplicationError) as denied_read:
            await KnowledgeApplicationService.list_project_documents(
                session, principal, unselected["project_id"]
            )
        assert denied_read.value.status_code == 403

        with pytest.raises(ApplicationError) as denied_write:
            await KnowledgeApplicationService.upload_project_document(
                session,
                principal,
                unselected["project_id"],
                filename="denied.txt",
                content_type="text/plain",
                content=b"no",
            )
        assert denied_write.value.status_code == 403

        allowed = await KnowledgeApplicationService.upload_project_document(
            session,
            principal,
            selected["project_id"],
            filename="selected.txt",
            content_type="text/plain",
            content=b"selected",
        )
        assert allowed.project_public_id == selected["project_id"]

        async with env.factory() as check:
            unselected_project_id = await check.scalar(
                select(ProjectModel.id).where(
                    ProjectModel.public_id == unselected["project_id"]
                )
            )
            unselected_count = await check.scalar(
                select(func.count())
                .select_from(KnowledgeDocumentModel)
                .where(
                    KnowledgeDocumentModel.project_id == unselected_project_id
                )
            )
        assert unselected_count == 0
