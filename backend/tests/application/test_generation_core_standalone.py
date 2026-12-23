"""A01-06：直接调用真实生成/计算核心，不依赖项目、候选、聊天或阶段状态。"""

import json

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from backend.api.modules.requirements_core.public import GraphPatchEngine
from backend.core.generators.actors_generator import ActorsGenerator, ActorsGeneratorInput
from backend.database.model import (
    ActorModel,
    Base,
    BranchWorkspaceModel,
    ChoiceGroupModel,
    ChoiceModel,
    ProjectModel,
    RequirementBranchModel,
)


class _FakeLLMHandler:
    def __init__(self):
        self.calls = []

    async def call_llm(self, prompt, query="", print_log=True, protected_inputs=()):
        self.calls.append({"prompt": prompt, "query": query})
        return json.dumps(
            {"actors": [{"name": f"Actor {len(self.calls)}", "description": "generated"}]}
        )


@pytest.mark.asyncio
async def test_actors_generator_runs_without_application_state():
    generator = ActorsGenerator()
    generator._llm_handler = _FakeLLMHandler()

    first = await generator.generate(
        ActorsGeneratorInput(user_requirements="First requirement set")
    )
    second = await generator.generate(
        ActorsGeneratorInput(user_requirements="Second requirement set", user_feedback="more")
    )

    assert first["actors"][0]["name"] == "Actor 1"
    assert second["actors"][0]["name"] == "Actor 2"
    assert len(generator._llm_handler.calls) == 2
    assert "Second requirement set" in generator._llm_handler.calls[1]["prompt"]


@pytest.fixture
async def patch_environment(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'patch.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        session.add(
            ProjectModel(
                id=1,
                public_id="project",
                name="Project",
                description="",
                user_requirements="",
                owner_user_id=1,
            )
        )
        session.add(
            RequirementBranchModel(
                id=1,
                public_id="main",
                project_id=1,
                name="main",
                is_default=True,
                is_protected=False,
                created_by_user_id=1, responsible_user_id=1,
            )
        )
        await session.flush()
        session.add(BranchWorkspaceModel(id=1, project_id=1, branch_id=1))
        await session.commit()

    yield session_factory, engine, session

    await engine.dispose()


@pytest.mark.asyncio
async def test_graph_patch_engine_applies_without_candidate_or_commit(patch_environment):
    session_factory, _engine, session = patch_environment
    engine = GraphPatchEngine()

    commits = []
    def _count_commit(_session):
        commits.append(1)
    event.listen(Session, "after_commit", _count_commit)
    try:
        await engine.apply_patch(
            project_id=1,
            patch={
                "addNodes": [
                    {"kind": "actor", "temp_id": "a1", "name": "Actor", "description": "first"}
                ]
            },
            session=session,
            workspace_id=1,
        )
        created = (
            await session.execute(select(ActorModel).where(ActorModel.project_id == 1))
        ).scalar_one()
        await engine.apply_patch(
            project_id=1,
            patch={
                "updateNodes": [
                    {"kind": "actor", "id": created.id, "name": "Actor renamed"}
                ]
            },
            session=session,
            workspace_id=1,
        )
    finally:
        event.remove(Session, "after_commit", _count_commit)

    assert commits == []
    assert (await session.execute(select(func.count()).select_from(ChoiceGroupModel))).scalar_one() == 0
    assert (await session.execute(select(func.count()).select_from(ChoiceModel))).scalar_one() == 0

    actor = (
        await session.execute(select(ActorModel).where(ActorModel.project_id == 1))
    ).scalar_one()
    assert actor.name == "Actor renamed"

    await session.commit()
    async with session_factory() as fresh:
        persisted = (
            await fresh.execute(select(ActorModel).where(ActorModel.project_id == 1))
        ).scalar_one()
        assert persisted.name == "Actor renamed"
