from backend.api.modules.project_lifecycle.application.contracts import (
    BlankProjectResult,
    CreateBlankProjectCommand,
)
from backend.application.errors import ApplicationError
from backend.core.generators.blank_project_generator import (
    BlankProjectGenerator,
    BlankProjectGeneratorInput,
)

_WORKSPACE_ERROR_STATUS = {
    "workspace_not_found": 404,
    "forbidden": 403,
    "workspace_inactive": 400,
}


class BlankProjectService:
    def __init__(self):
        self._blank_project_generator = BlankProjectGenerator()

    def requires_generation(self, command: CreateBlankProjectCommand) -> bool:
        return (
            self._normalize_optional_text(command.project_name) is None
            or self._normalize_optional_text(command.project_description) is None
        )

    async def create_project(
        self,
        command: CreateBlankProjectCommand,
        session,
    ) -> BlankProjectResult:
        from backend.database.model import ProjectModel

        normalized_name = self._normalize_optional_text(command.project_name)
        normalized_description = self._normalize_optional_text(
            command.project_description
        )

        if normalized_name is None or normalized_description is None:
            raw = await self._blank_project_generator.generate(
                BlankProjectGeneratorInput(
                    user_requirements=command.user_requirements,
                )
            )

            generated_name = raw.get("project_name")
            generated_description = raw.get("project_description")

            if not generated_name or not generated_description:
                raise ApplicationError("invalid_project_payload", 502)

            normalized_name = normalized_name or generated_name
            normalized_description = (
                normalized_description or generated_description
            )

        project = ProjectModel(
            name=normalized_name,
            description=normalized_description,
            user_requirements=command.user_requirements,
            owner_user_id=command.owner_user_id,
        )

        session.add(project)
        await session.flush()

        # Bind creation-phase knowledge workspace if provided
        if command.knowledge_workspace_id:
            from backend.services.knowledge.workspace import KnowledgeWorkspaceService
            try:
                await KnowledgeWorkspaceService.bind_workspace_to_project(
                    session=session,
                    workspace_public_id=command.knowledge_workspace_id,
                    project_id=project.id,
                    owner_user_id=command.owner_user_id,
                )
            except ValueError as error:
                code = str(error)
                raise ApplicationError(
                    code,
                    _WORKSPACE_ERROR_STATUS.get(code, 400),
                ) from error

        # The project is still empty here, so version control starts directly on the current schema.
        from backend.api.modules.version_control.public import initialize_project_version_control
        await session.run_sync(lambda s: initialize_project_version_control(s, project))

        await session.flush()

        return BlankProjectResult(
            project_id=project.public_id,
            project_name=project.name,
            project_description=project.description,
            message="project_created",
        )

    @staticmethod
    def _normalize_optional_text(value: str | None) -> str | None:
        if value is None:
            return None

        value = value.strip()

        return value or None
