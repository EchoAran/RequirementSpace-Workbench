"""知识模块公开应用入口。

B/其他模块只通过稳定公开引用（workspace/document/project public_id）调用本模块；
这里统一执行当前用户、归属、项目成员/角色和委托 scope 检查。HTTP 路由只负责
multipart 适配与后台任务调度，读写语义与本入口共用。
"""

from __future__ import annotations

import hashlib
import os
import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.modules.project_knowledge.schemas import (
    KnowledgeDocumentResponse,
    KnowledgeWorkspaceResponse,
)
from backend.application.access import (
    ensure_project_role,
    require_project_member,
)
from backend.application.context import Principal
from backend.application.errors import ApplicationError
from backend.core import config
from backend.database.model import (
    KnowledgeChunkModel,
    KnowledgeDocumentModel,
    KnowledgeWorkspaceModel,
    ProjectModel,
    UserModel,
)
from backend.services.knowledge.chunking import KnowledgeChunkingService
from backend.services.knowledge.conversion import KnowledgeConversionService
from backend.services.knowledge.workspace import KnowledgeWorkspaceService

__all__ = [
    "KnowledgeApplicationService",
    "KnowledgeChunkingService",
    "KnowledgeConversionService",
    "KnowledgeDocumentResponse",
    "KnowledgeWorkspaceResponse",
    "KnowledgeWorkspaceService",
]


def _ensure_enabled() -> None:
    if not config.KNOWLEDGE_BASE_ENABLED:
        raise ApplicationError("knowledge_base_disabled", 403)


def _ensure_scope(principal: Principal, scope: str) -> None:
    delegation = principal.delegation
    if delegation is not None and scope not in delegation.scopes:
        raise ApplicationError(
            "insufficient_scope",
            403,
            detail={"code": "insufficient_scope", "required_scope": scope},
        )


async def _require_active_user(
    session: AsyncSession, principal: Principal
) -> UserModel:
    user = await session.get(UserModel, principal.user_id)
    if user is None:
        raise ApplicationError("authentication_required", 401)
    if not user.is_active:
        raise ApplicationError("account_disabled", 401)
    return user


def _safe_delete_file(file_path: str) -> None:
    if not file_path:
        return
    abs_storage_dir = os.path.normcase(os.path.abspath(config.KNOWLEDGE_STORAGE_DIR))
    abs_file_path = os.path.normcase(os.path.abspath(file_path))
    if os.path.commonpath([abs_storage_dir, abs_file_path]) != abs_storage_dir:
        return
    if os.path.exists(file_path):
        os.remove(file_path)


def _safe_filename(filename: str, ext: str) -> str:
    safe = "".join(
        char for char in filename if char.isalnum() or char in (".", "_", "-")
    ).rstrip()
    if not safe or safe.startswith("."):
        return f"upload{ext}"
    return safe


def _validate_upload(filename: str, content: bytes) -> tuple[str, int, str]:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in config.KNOWLEDGE_ALLOWED_EXTENSIONS:
        raise ApplicationError(
            "file_type_not_allowed",
            400,
            detail=(
                "file_type_not_allowed: allowed extensions are "
                f"{','.join(config.KNOWLEDGE_ALLOWED_EXTENSIONS)}"
            ),
        )
    file_size = len(content)
    if file_size == 0:
        raise ApplicationError("file_is_empty", 400)
    max_bytes = config.KNOWLEDGE_MAX_FILE_SIZE_MB * 1024 * 1024
    if file_size > max_bytes:
        raise ApplicationError(
            "file_too_large",
            400,
            detail=(
                "file_too_large: max allowed size is "
                f"{config.KNOWLEDGE_MAX_FILE_SIZE_MB}MB"
            ),
        )
    return ext, file_size, hashlib.sha256(content).hexdigest()


async def _ensure_workspace_quota(
    session: AsyncSession, workspace_id: int, file_size: int
) -> None:
    used = await session.scalar(
        select(func.sum(KnowledgeDocumentModel.file_size))
        .where(KnowledgeDocumentModel.workspace_id == workspace_id)
        .where(KnowledgeDocumentModel.status != "deleted")
    )
    limit = config.KNOWLEDGE_MAX_PROJECT_STORAGE_MB * 1024 * 1024
    if (used or 0) + file_size > limit:
        raise ApplicationError(
            "workspace_storage_limit_exceeded",
            400,
            detail=(
                "workspace_storage_limit_exceeded: limit is "
                f"{config.KNOWLEDGE_MAX_PROJECT_STORAGE_MB}MB"
            ),
        )


async def _ensure_project_quota(
    session: AsyncSession, project_id: int, file_size: int
) -> None:
    used = await session.scalar(
        select(func.sum(KnowledgeDocumentModel.file_size))
        .where(KnowledgeDocumentModel.project_id == project_id)
        .where(KnowledgeDocumentModel.status != "deleted")
    )
    limit = config.KNOWLEDGE_MAX_PROJECT_STORAGE_MB * 1024 * 1024
    if (used or 0) + file_size > limit:
        raise ApplicationError(
            "project_storage_limit_exceeded",
            400,
            detail=(
                "project_storage_limit_exceeded: limit is "
                f"{config.KNOWLEDGE_MAX_PROJECT_STORAGE_MB}MB"
            ),
        )


def _workspace_dto(workspace: KnowledgeWorkspaceModel) -> KnowledgeWorkspaceResponse:
    return KnowledgeWorkspaceResponse(
        public_id=workspace.public_id,
        project_public_id=None,
        scope=workspace.scope,
        status=workspace.status,
        created_at=workspace.created_at,
        updated_at=workspace.updated_at,
    )


def _document_dto(
    document: KnowledgeDocumentModel,
    *,
    workspace_public_id: str | None,
    project_public_id: str | None,
) -> KnowledgeDocumentResponse:
    return KnowledgeDocumentResponse(
        public_id=document.public_id,
        workspace_public_id=workspace_public_id,
        project_public_id=project_public_id,
        original_filename=document.original_filename,
        content_type=document.content_type,
        file_size=document.file_size,
        sha256=document.sha256,
        status=document.status,
        ai_enabled=document.ai_enabled,
        error_message=document.error_message,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


class KnowledgeApplicationService:
    @staticmethod
    async def create_account_workspace(
        session: AsyncSession, principal: Principal
    ) -> KnowledgeWorkspaceResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        workspace = KnowledgeWorkspaceModel(
            owner_user_id=principal.user_id,
            scope="project_creation",
            status="active",
        )
        session.add(workspace)
        await session.commit()
        await session.refresh(workspace)
        return _workspace_dto(workspace)

    @staticmethod
    async def _owned_workspace(
        session: AsyncSession, principal: Principal, workspace_public_id: str
    ) -> KnowledgeWorkspaceModel:
        workspace = await session.scalar(
            select(KnowledgeWorkspaceModel).where(
                KnowledgeWorkspaceModel.public_id == workspace_public_id,
                KnowledgeWorkspaceModel.owner_user_id == principal.user_id,
            )
        )
        if workspace is None:
            raise ApplicationError("workspace_not_found", 404)
        return workspace

    @staticmethod
    async def list_workspace_documents(
        session: AsyncSession, principal: Principal, workspace_public_id: str
    ) -> list[KnowledgeDocumentResponse]:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:read")
        await _require_active_user(session, principal)
        workspace = await KnowledgeApplicationService._owned_workspace(
            session, principal, workspace_public_id
        )
        result = await session.execute(
            select(KnowledgeDocumentModel)
            .where(KnowledgeDocumentModel.workspace_id == workspace.id)
            .where(KnowledgeDocumentModel.status != "deleted")
        )
        return [
            _document_dto(
                document,
                workspace_public_id=workspace.public_id,
                project_public_id=None,
            )
            for document in result.scalars().all()
        ]

    @staticmethod
    async def list_project_documents(
        session: AsyncSession, principal: Principal, project_public_id: str
    ) -> list[KnowledgeDocumentResponse]:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:read")
        await _require_active_user(session, principal)
        access = await require_project_member(
            session,
            project_public_id,
            principal.user_id,
            delegation=principal.delegation,
        )
        result = await session.execute(
            select(KnowledgeDocumentModel)
            .where(KnowledgeDocumentModel.project_id == access.project.id)
            .where(KnowledgeDocumentModel.status != "deleted")
        )
        return [
            _document_dto(
                document,
                workspace_public_id=None,
                project_public_id=access.project.public_id,
            )
            for document in result.scalars().all()
        ]

    @staticmethod
    async def upload_workspace_document(
        session: AsyncSession,
        principal: Principal,
        workspace_public_id: str,
        *,
        filename: str,
        content_type: str,
        content: bytes,
    ) -> KnowledgeDocumentResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        workspace = await KnowledgeApplicationService._owned_workspace(
            session, principal, workspace_public_id
        )
        ext, file_size, sha256_hash = _validate_upload(filename, content)
        await _ensure_workspace_quota(session, workspace.id, file_size)

        document_public_id = str(uuid.uuid4())
        workspace_dir = os.path.join(
            config.KNOWLEDGE_STORAGE_DIR, "workspaces", workspace.public_id
        )
        os.makedirs(workspace_dir, exist_ok=True)
        storage_path = os.path.join(
            workspace_dir, f"{document_public_id}_{_safe_filename(filename, ext)}"
        )
        with open(storage_path, "wb") as handle:
            handle.write(content)

        document = KnowledgeDocumentModel(
            public_id=document_public_id,
            workspace_id=workspace.id,
            project_id=None,
            owner_user_id=principal.user_id,
            original_filename=filename,
            content_type=content_type or "application/octet-stream",
            file_size=file_size,
            sha256=sha256_hash,
            storage_path=storage_path,
            status="uploaded",
            ai_enabled=True,
        )
        session.add(document)
        await session.commit()
        await session.refresh(document)
        return _document_dto(
            document,
            workspace_public_id=workspace.public_id,
            project_public_id=None,
        )

    @staticmethod
    async def upload_project_document(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        *,
        filename: str,
        content_type: str,
        content: bytes,
    ) -> KnowledgeDocumentResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        access = await require_project_member(
            session,
            project_public_id,
            principal.user_id,
            delegation=principal.delegation,
        )
        ensure_project_role(access, ("owner", "admin", "editor"))
        ext, file_size, sha256_hash = _validate_upload(filename, content)
        await _ensure_project_quota(session, access.project.id, file_size)

        document_public_id = str(uuid.uuid4())
        project_dir = os.path.join(
            config.KNOWLEDGE_STORAGE_DIR, "projects", access.project.public_id
        )
        os.makedirs(project_dir, exist_ok=True)
        storage_path = os.path.join(
            project_dir, f"{document_public_id}_{_safe_filename(filename, ext)}"
        )
        with open(storage_path, "wb") as handle:
            handle.write(content)

        document = KnowledgeDocumentModel(
            public_id=document_public_id,
            workspace_id=None,
            project_id=access.project.id,
            owner_user_id=principal.user_id,
            original_filename=filename,
            content_type=content_type or "application/octet-stream",
            file_size=file_size,
            sha256=sha256_hash,
            storage_path=storage_path,
            status="uploaded",
            ai_enabled=True,
        )
        session.add(document)
        await session.commit()
        await session.refresh(document)
        return _document_dto(
            document,
            workspace_public_id=None,
            project_public_id=access.project.public_id,
        )

    @staticmethod
    async def _workspace_document(
        session: AsyncSession,
        principal: Principal,
        workspace: KnowledgeWorkspaceModel,
        document_public_id: str,
    ) -> KnowledgeDocumentModel:
        document = await session.scalar(
            select(KnowledgeDocumentModel).where(
                KnowledgeDocumentModel.public_id == document_public_id,
                KnowledgeDocumentModel.workspace_id == workspace.id,
                KnowledgeDocumentModel.status != "deleted",
            )
        )
        if document is None:
            raise ApplicationError("document_not_found", 404)
        return document

    @staticmethod
    async def _project_document(
        session: AsyncSession,
        project: ProjectModel,
        document_public_id: str,
    ) -> KnowledgeDocumentModel:
        document = await session.scalar(
            select(KnowledgeDocumentModel).where(
                KnowledgeDocumentModel.public_id == document_public_id,
                KnowledgeDocumentModel.project_id == project.id,
                KnowledgeDocumentModel.status != "deleted",
            )
        )
        if document is None:
            raise ApplicationError("document_not_found", 404)
        return document

    @staticmethod
    async def delete_workspace_document(
        session: AsyncSession,
        principal: Principal,
        workspace_public_id: str,
        document_public_id: str,
    ) -> str:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        workspace = await KnowledgeApplicationService._owned_workspace(
            session, principal, workspace_public_id
        )
        document = await KnowledgeApplicationService._workspace_document(
            session, principal, workspace, document_public_id
        )
        document.status = "deleted"
        await session.execute(
            delete(KnowledgeChunkModel).where(
                KnowledgeChunkModel.document_id == document.id
            )
        )
        await session.commit()
        _safe_delete_file(document.storage_path)
        _safe_delete_file(document.markdown_path)
        return document.public_id

    @staticmethod
    async def delete_project_document(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        document_public_id: str,
    ) -> str:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        access = await require_project_member(
            session,
            project_public_id,
            principal.user_id,
            delegation=principal.delegation,
        )
        ensure_project_role(access, ("owner", "admin", "editor"))
        document = await KnowledgeApplicationService._project_document(
            session, access.project, document_public_id
        )
        if document.owner_user_id != principal.user_id and access.member_role not in (
            "owner",
            "admin",
        ):
            raise ApplicationError("insufficient_project_role", 403)
        document.status = "deleted"
        await session.execute(
            delete(KnowledgeChunkModel).where(
                KnowledgeChunkModel.document_id == document.id
            )
        )
        await session.commit()
        _safe_delete_file(document.storage_path)
        _safe_delete_file(document.markdown_path)
        return document.public_id

    @staticmethod
    async def retry_workspace_document(
        session: AsyncSession,
        principal: Principal,
        workspace_public_id: str,
        document_public_id: str,
    ) -> KnowledgeDocumentResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        workspace = await KnowledgeApplicationService._owned_workspace(
            session, principal, workspace_public_id
        )
        document = await KnowledgeApplicationService._workspace_document(
            session, principal, workspace, document_public_id
        )
        document.status = "uploaded"
        document.error_message = None
        await session.commit()
        await session.refresh(document)
        return _document_dto(
            document,
            workspace_public_id=workspace.public_id,
            project_public_id=None,
        )

    @staticmethod
    async def retry_project_document(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        document_public_id: str,
    ) -> KnowledgeDocumentResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        access = await require_project_member(
            session,
            project_public_id,
            principal.user_id,
            delegation=principal.delegation,
        )
        ensure_project_role(access, ("owner", "admin", "editor"))
        document = await KnowledgeApplicationService._project_document(
            session, access.project, document_public_id
        )
        document.status = "uploaded"
        document.error_message = None
        await session.commit()
        await session.refresh(document)
        return _document_dto(
            document,
            workspace_public_id=None,
            project_public_id=access.project.public_id,
        )

    @staticmethod
    async def set_project_document_ai_enabled(
        session: AsyncSession,
        principal: Principal,
        project_public_id: str,
        document_public_id: str,
        ai_enabled: bool,
    ) -> KnowledgeDocumentResponse:
        _ensure_enabled()
        _ensure_scope(principal, "knowledge:write")
        await _require_active_user(session, principal)
        access = await require_project_member(
            session,
            project_public_id,
            principal.user_id,
            delegation=principal.delegation,
        )
        ensure_project_role(access, ("owner", "admin", "editor"))
        document = await KnowledgeApplicationService._project_document(
            session, access.project, document_public_id
        )
        document.ai_enabled = ai_enabled
        await session.commit()
        await session.refresh(document)
        return _document_dto(
            document,
            workspace_public_id=None,
            project_public_id=access.project.public_id,
        )
