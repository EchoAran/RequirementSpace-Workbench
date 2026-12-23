"""A02: Core revision CAS must synchronize an already-loaded workspace ORM instance."""

from __future__ import annotations

import sqlalchemy as sa
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.api.modules.version_control.public import (
    create_initial_workspace,
    resolve_state,
)
from backend.application.errors import ApplicationError
from backend.application.operations import (
    OperationState,
    _claim_workspace_revision,
)
from backend.database.model import (
    Base,
    BranchWorkspaceModel,
    ProjectModel,
    RequirementBranchModel,
)


def _seed(engine, revision: int):
    with Session(engine) as session:
        project = ProjectModel(
            name="Identity sync",
            description="",
            owner_user_id=1,
            user_requirements="",
        )
        session.add(project)
        session.flush()
        branch, workspace = create_initial_workspace(session, project)
        workspace.model_revision = revision
        session.commit()
        return project.id, project.public_id, branch.public_id, workspace.id


@pytest.mark.parametrize("preload", [True, False])
def test_claim_revision_syncs_loaded_workspace_for_shared_resolve_state(
    tmp_path, preload
):
    engine = create_engine(f"sqlite:///{tmp_path / f'identity_{preload}.sqlite'}")
    Base.metadata.create_all(engine)
    project_id, project_public_id, branch_public_id, workspace_id = _seed(engine, 3)

    session = Session(engine, expire_on_commit=False, autoflush=False)
    try:
        held = session.get(BranchWorkspaceModel, workspace_id) if preload else None
        if preload:
            assert held is not None
            assert held.model_revision == 3
        initial = session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
        assert initial == 3
        identity_key = session.identity_key(BranchWorkspaceModel, workspace_id)
        if preload:
            reference = resolve_state(
                session, project_id, f"workspace:{branch_public_id}"
            )[1]
            assert reference.model_revision == 3
        else:
            assert session.identity_map.get(identity_key) is None

        operation = OperationState(
            method="POST",
            path="/api/projects/{id}/actors",
            operation_id="requirement.actor.create",
            expected_model_revision=initial,
        )
        statements: list[str] = []

        def capture(
            _conn, _cursor, statement, _parameters, _context, _executemany
        ) -> None:
            statements.append(statement)

        sa.event.listen(engine, "before_cursor_execute", capture)
        try:
            claimed = _claim_workspace_revision(session, workspace_id, operation)
        finally:
            sa.event.remove(engine, "before_cursor_execute", capture)

        assert claimed == 4
        assert len(statements) == 1, statements
        assert statements[0].lstrip().upper().startswith("UPDATE")
        assert "branch_workspaces" in statements[0]
        sql_revision = session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
        assert sql_revision == claimed
        assert not session.dirty
        assert not session.new
        if preload:
            assert session.identity_map.get(identity_key) is held
            assert held.model_revision == claimed
        else:
            assert session.identity_map.get(identity_key) is None
        shared = resolve_state(
            session, project_id, f"workspace:{branch_public_id}"
        )[1]
        assert shared.model_revision == claimed == sql_revision
        if preload:
            assert held.model_revision == shared.model_revision

        session.rollback()
        rolled_back = session.scalar(
            select(BranchWorkspaceModel.model_revision).where(
                BranchWorkspaceModel.id == workspace_id
            )
        )
        assert rolled_back == initial
        assert (
            resolve_state(session, project_id, f"workspace:{branch_public_id}")[
                1
            ].model_revision
            == initial
        )

        stale = OperationState(
            method="POST",
            path="/api/projects/{id}/actors",
            operation_id="requirement.actor.create",
            expected_model_revision=initial - 1,
        )
        with pytest.raises(ApplicationError) as error:
            _claim_workspace_revision(session, workspace_id, stale)
        assert error.value.code == "revision_conflict"
        assert (
            session.scalar(
                select(BranchWorkspaceModel.model_revision).where(
                    BranchWorkspaceModel.id == workspace_id
                )
            )
            == initial
        )
    finally:
        session.close()
        engine.dispose()
