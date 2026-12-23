from fastapi import APIRouter, BackgroundTasks, Depends, File, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.modules.project_knowledge.public import KnowledgeApplicationService
from backend.application.access import load_principal
from backend.database.database import get_session
from backend.database.model import UserModel
from backend.services.knowledge.conversion import KnowledgeConversionService

from .schemas import (
    KnowledgeDocumentPatchRequest,
    KnowledgeDocumentResponse,
    KnowledgeWorkspaceResponse,
)

config_router = APIRouter(tags=["project_knowledge"])


def require_knowledge_base_enabled():
    from backend.core.config import KNOWLEDGE_BASE_ENABLED

    if not KNOWLEDGE_BASE_ENABLED:
        from fastapi import HTTPException

        raise HTTPException(status_code=403, detail="knowledge_base_disabled")


@config_router.get("/api/knowledge/config")
async def get_knowledge_config():
    from backend.core.config import KNOWLEDGE_BASE_ENABLED

    return {"enabled": KNOWLEDGE_BASE_ENABLED}


router = APIRouter(
    tags=["project_knowledge"],
    dependencies=[Depends(require_knowledge_base_enabled)],
)


@router.post(
    "/api/knowledge_workspaces",
    response_model=KnowledgeWorkspaceResponse,
    status_code=201,
)
async def create_knowledge_workspace(
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Create a new temporary knowledge workspace for onboarding/project creation."""
    principal = await load_principal(session, user.id)
    return await KnowledgeApplicationService.create_account_workspace(
        session, principal
    )


@router.get(
    "/api/knowledge_workspaces/{workspace_id}/documents",
    response_model=list[KnowledgeDocumentResponse],
)
async def list_workspace_documents(
    workspace_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    return await KnowledgeApplicationService.list_workspace_documents(
        session, principal, workspace_id
    )


@router.post(
    "/api/knowledge_workspaces/{workspace_id}/documents",
    response_model=KnowledgeDocumentResponse,
    status_code=201,
)
async def upload_workspace_document(
    workspace_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Upload a document through the shared knowledge application contract."""
    content = await file.read()
    principal = await load_principal(session, user.id)
    document = await KnowledgeApplicationService.upload_workspace_document(
        session,
        principal,
        workspace_id,
        filename=file.filename or "unnamed",
        content_type=file.content_type or "application/octet-stream",
        content=content,
    )
    background_tasks.add_task(
        KnowledgeConversionService.convert_document_by_public_id,
        document.public_id,
        session.bind,
    )
    return document


@router.delete("/api/knowledge_workspaces/{workspace_id}/documents/{document_id}")
async def delete_workspace_document(
    workspace_id: str,
    document_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    public_id = await KnowledgeApplicationService.delete_workspace_document(
        session, principal, workspace_id, document_id
    )
    return {"message": "document_deleted", "public_id": public_id}


@router.post(
    "/api/knowledge_workspaces/{workspace_id}/documents/{document_id}/retry",
    response_model=KnowledgeDocumentResponse,
)
async def retry_workspace_document(
    workspace_id: str,
    document_id: str,
    background_tasks: BackgroundTasks,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    document = await KnowledgeApplicationService.retry_workspace_document(
        session, principal, workspace_id, document_id
    )
    background_tasks.add_task(
        KnowledgeConversionService.convert_document_by_public_id,
        document.public_id,
        session.bind,
    )
    return document


@router.get(
    "/api/projects/{project_id}/knowledge/documents",
    response_model=list[KnowledgeDocumentResponse],
)
async def list_project_documents(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    return await KnowledgeApplicationService.list_project_documents(
        session, principal, project_id
    )


@router.post(
    "/api/projects/{project_id}/knowledge/documents",
    response_model=KnowledgeDocumentResponse,
    status_code=201,
)
async def upload_project_document(
    project_id: str,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """Upload a document to the project through the shared application contract."""
    content = await file.read()
    principal = await load_principal(session, user.id)
    document = await KnowledgeApplicationService.upload_project_document(
        session,
        principal,
        project_id,
        filename=file.filename or "unnamed",
        content_type=file.content_type or "application/octet-stream",
        content=content,
    )
    background_tasks.add_task(
        KnowledgeConversionService.convert_document_by_public_id,
        document.public_id,
        session.bind,
    )
    return document


@router.delete("/api/projects/{project_id}/knowledge/documents/{document_id}")
async def delete_project_document(
    project_id: str,
    document_id: str,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    public_id = await KnowledgeApplicationService.delete_project_document(
        session, principal, project_id, document_id
    )
    return {"message": "document_deleted", "public_id": public_id}


@router.post(
    "/api/projects/{project_id}/knowledge/documents/{document_id}/retry",
    response_model=KnowledgeDocumentResponse,
)
async def retry_project_document(
    project_id: str,
    document_id: str,
    background_tasks: BackgroundTasks,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    document = await KnowledgeApplicationService.retry_project_document(
        session, principal, project_id, document_id
    )
    background_tasks.add_task(
        KnowledgeConversionService.convert_document_by_public_id,
        document.public_id,
        session.bind,
    )
    return document


@router.patch(
    "/api/projects/{project_id}/knowledge/documents/{document_id}",
    response_model=KnowledgeDocumentResponse,
)
async def patch_project_document(
    project_id: str,
    document_id: str,
    request_data: KnowledgeDocumentPatchRequest,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    principal = await load_principal(session, user.id)
    return await KnowledgeApplicationService.set_project_document_ai_enabled(
        session,
        principal,
        project_id,
        document_id,
        request_data.ai_enabled,
    )
