import os
import tempfile
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from backend.api.modules.decision_workflow.choice_group.application.choice_service import ChoiceService
from backend.api.modules.decision_workflow.choice_group.application.contracts import AcceptChoiceCommand
from backend.application.errors import ApplicationError
from backend.application.executor import ApplicationExecutor
from backend.application.operations import (
    WRITE_BASIS_INITIALIZATION,
    system_operation,
)
from backend.database.model import (
    ActorModel,
    AuditLogModel,
    Base,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    ProjectModel,
    RequirementBranchModel,
)


@pytest.fixture
async def sqlite_factory():
    path = os.path.join(tempfile.gettempdir(), f"rs_atomicity_{uuid.uuid4().hex}.db")
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(ProjectModel(id=1, public_id="project", name="Project", description="", user_requirements="", owner_user_id=1))
        await session.flush()
        session.add(RequirementBranchModel(id=1, project_id=1, name="test", is_protected=False, created_by_user_id=1, responsible_user_id=1))
        await session.flush()
        session.add(BranchWorkspaceModel(id=1, project_id=1, branch_id=1))
        await session.flush()
        session.add(ChoiceGroupModel(id=1, project_id=1, workspace_id=1, status="open", selection_mode="single"))
        session.add(ChoiceModel(
            id=1,
            choice_group_id=1,
            workspace_id=1,
            title="Add actor",
            rationale="",
            status="candidate",
            patch={"addNodes": [{"kind": "actor", "tempId": "tmp_actor", "actorName": "Rollback Actor", "actorDescription": "x"}]},
            apply_mode="patch",
        ))
        await session.commit()
    yield factory
    await engine.dispose()
    os.remove(path)


async def _assert_no_trace(factory):
    async with factory() as verify:
        actors = (await verify.execute(select(ActorModel).where(ActorModel.name == "Rollback Actor"))).scalars().all()
        choice = await verify.get(ChoiceModel, 1)
        group = await verify.get(ChoiceGroupModel, 1)
        audits = (await verify.execute(select(func.count(AuditLogModel.id)))).scalar_one()
        assert actors == []
        assert choice.status == "candidate"
        assert group.status == "open"
        assert audits == 0


@pytest.mark.asyncio
async def test_patch_accept_rolls_back_without_prior_writes(sqlite_factory):
    async with sqlite_factory() as session:
        system_operation(
            session,
            operation_id="test.atomicity.setup",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        async def operation():
            await ChoiceService().accept_choice(
                AcceptChoiceCommand(project_id=1, choice_id=1, workspace_id=1),
                session,
            )
            raise ApplicationError("outer_failure", 500)

        with pytest.raises(ApplicationError, match="outer_failure"):
            await ApplicationExecutor(session).execute(operation)

    await _assert_no_trace(sqlite_factory)


@pytest.mark.asyncio
async def test_patch_accept_rolls_back_with_prior_writes(sqlite_factory):
    async with sqlite_factory() as session:
        system_operation(
            session,
            operation_id="test.atomicity.setup",
            write_basis=WRITE_BASIS_INITIALIZATION,
            resource_scope="project=project",
        )
        async def operation():
            session.add(ActorModel(project_id=1, workspace_id=1, name="Prior Actor", description="prior"))
            await session.flush()
            await ChoiceService().accept_choice(
                AcceptChoiceCommand(project_id=1, choice_id=1, workspace_id=1),
                session,
            )
            raise ApplicationError("outer_failure", 500)

        with pytest.raises(ApplicationError, match="outer_failure"):
            await ApplicationExecutor(session).execute(operation)

    await _assert_no_trace(sqlite_factory)
    async with sqlite_factory() as verify:
        prior = (await verify.execute(select(ActorModel).where(ActorModel.name == "Prior Actor"))).scalars().all()
        assert prior == []
