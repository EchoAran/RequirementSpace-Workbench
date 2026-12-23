from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.dependencies.auth import get_current_user
from backend.api.dependencies.llm import content_locale_context, llm_context_manager
from backend.api.dependencies.ownership import require_owned_project
from backend.api.dependencies.project_access import (
    require_project_member,
    require_project_owner,
)
from backend.api.modules.project_lifecycle.ports import get_project_service
from backend.api.modules.project_lifecycle.schemas.project import (
    ActivityFeedResponse,
    JobListResponse,
    JobRefResponse,
    PerceptionSlotDeleteResponse,
    ProjectDeleteResponse,
    HistoricalProjectDetailResponse,
    ProjectDetailResponse,
    ProjectListItemResponse,
    SharedProjectionResponse,
    ProjectUpdateRequest,
    ProjectUpdateResponse,
    ScopeImpactPreviewRequest,
    ScopeImpactPreviewResponse,
    StageProgressResponse,
    StageTransitionRequest,
    StageTransitionResponse,
    WorkspaceHydrationResponse,
)
from backend.api.dependencies.version_control import reject_commit_write
from backend.core.locale import resolve_effective_locale
from backend.database.model import ProjectModel, UserModel


class LazyProjectServiceProxy:
    def __getattr__(self, name):
        return getattr(get_project_service(), name)

project_service = LazyProjectServiceProxy()
from backend.database.database import close_session_safely, get_session
from backend.api.modules.project_lifecycle.application.read_views import (
    PROJECTION_COLLECTIONS,
    PROJECTION_OBJECT_FIELDS,
    _build_export_basis,
    _localize_timestamps,
    _projection_cursor_binding,
    _projection_payload,
    _projection_relations,
    _projection_rule_links,
    _projection_scenarios,
    _readref_historical_content,
    build_project_json_export,
    build_shared_projection,
)


def _spl_attachment_disposition(filename: str) -> str:
    fallback = filename.encode("ascii", "ignore").decode("ascii").strip() or "requirement-space.spl"
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(filename)}'


router = APIRouter(
    prefix="/api/projects",
    tags=["projects"],
)


@router.get(
    "",
    response_model=list[ProjectListItemResponse],
)
async def list_projects(
    request: Request,
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    projects = await project_service.list_projects(user_id=user.id, session=session)
    delegation = getattr(request.state, "delegation", None)
    if delegation is not None and delegation.project_access_mode == "selected":
        return [
            item for item in projects if item.project_id in delegation.project_ids
        ]
    return projects
















def _parse_explicit_read_ref(ref: str | None) -> tuple[str, str] | None:
    if ref is None:
        return None
    if not isinstance(ref, str) or not ref.strip() or ":" not in ref:
        raise HTTPException(status_code=400, detail="invalid_read_ref")
    kind, value = ref.split(":", 1)
    if kind not in {"commit", "branch", "workspace"} or not value.strip():
        raise HTTPException(status_code=400, detail="invalid_read_ref")
    return kind, value.strip()






def _readref_detail_content(project, state, read_ref) -> dict:
    """Render an immutable ReadRef state using the public ProjectDetail schema."""
    metadata = state.get("project_metadata", {}) or {}
    unlocked = metadata.get("unlocked_stages", "") or ""
    stamp = "1970-01-01T00:00:00+00:00"
    actors = state.get("actors", [])
    features = state.get("features", [])
    scenarios = state.get("scenarios", [])
    objects = state.get("business_objects", [])
    flows = state.get("flows", [])
    rules = state.get("domain_rules", [])
    scopes = state.get("scopes", [])
    links = state.get("rule_links", [])
    actor_ids = {a["logical_uuid"]: i + 1 for i, a in enumerate(actors)}
    feature_ids = {f["logical_uuid"]: i + 1 for i, f in enumerate(features)}
    object_ids = {o["logical_uuid"]: i + 1 for i, o in enumerate(objects)}
    scenario_ids = {s["logical_uuid"]: i + 1 for i, s in enumerate(scenarios)}
    flow_ids = {f["logical_uuid"]: i + 1 for i, f in enumerate(flows)}
    rule_ids = {r["logical_uuid"]: i + 1 for i, r in enumerate(rules)}
    step_ids = {
        step["logical_uuid"]: i + 1
        for i, step in enumerate(
            step for flow in flows for step in flow.get("steps", [])
        )
    }
    transition_ids = {
        trans["logical_uuid"]: i + 1
        for i, trans in enumerate(
            trans for flow in flows for trans in flow.get("transitions", [])
        )
    }
    scope_by_feature = {
        scope.get("feature_logical_uuid"): scope for scope in scopes
    }
    scenario_by_feature: dict[str, list[dict]] = {}
    for scenario in scenarios:
        scenario_by_feature.setdefault(
            scenario.get("feature_logical_uuid"), []
        ).append(scenario)
    parent_by_child = {
        rel["child_feature_logical_uuid"]: rel["parent_feature_logical_uuid"]
        for rel in state.get("feature_relations", [])
    }
    children_by_parent: dict[str, list[str]] = {}
    for child, parent in parent_by_child.items():
        children_by_parent.setdefault(parent, []).append(child)

    def criterion(scenario, ac, index):
        return {
            "kind": "acceptance_criterion",
            "logicalUuid": ac.get("logical_uuid"),
            "criterionId": index + 1,
            "criterionContent": ac.get("content", ""),
            "confirmationStatus": ac.get("confirmation_status"),
            "updatedAt": stamp,
        }

    def scenario_detail(scenario):
        return {
            "kind": "scenario",
            "logicalUuid": scenario.get("logical_uuid"),
            "scenarioId": scenario_ids[scenario["logical_uuid"]],
            "scenarioName": scenario.get("name", ""),
            "scenarioContent": scenario.get("content", ""),
            "featureId": feature_ids.get(scenario.get("feature_logical_uuid")),
            "actorId": actor_ids.get(scenario.get("actor_logical_uuid")),
            "acceptanceCriteria": [
                criterion(scenario, ac, i)
                for i, ac in enumerate(scenario.get("acceptance_criteria", []))
            ],
            "confirmationStatus": scenario.get("confirmation_status"),
            "updatedAt": stamp,
        }

    def scope_detail(scope):
        return {
            "kind": "scope",
            "logicalUuid": scope.get("logical_uuid"),
            "scopeId": scopes.index(scope) + 1,
            "scopeStatus": scope.get("status", ""),
            "reason": scope.get("reason", ""),
            "positiveSummary": scope.get("positive_summary"),
            "negativeSummary": scope.get("negative_summary"),
            "positivePictureBase64": scope.get("positive_picture"),
            "negativePictureBase64": scope.get("negative_picture"),
            "kanoCategory": scope.get("kano_category"),
            "kanoCategoryName": scope.get("kano_category_name"),
            "confirmationStatus": scope.get("confirmation_status"),
            "updatedAt": stamp,
        }

    actor_details = [
        {
            "kind": "actor",
            "logicalUuid": actor.get("logical_uuid"),
            "actorId": actor_ids[actor["logical_uuid"]],
            "actorName": actor.get("name", ""),
            "actorDescription": actor.get("description", ""),
            "confirmationStatus": actor.get("confirmation_status"),
            "updatedAt": stamp,
        }
        for actor in actors
    ]
    feature_details = []
    for feature in features:
        logical = feature["logical_uuid"]
        feature_details.append(
            {
                "kind": "feature",
                "logicalUuid": logical,
                "featureId": feature_ids[logical],
                "featureName": feature.get("name", ""),
                "featureDescription": feature.get("description", ""),
                "actorIds": [
                    actor_ids[actor_uuid]
                    for actor_uuid in feature.get("actor_logical_uuids", [])
                    if actor_uuid in actor_ids
                ],
                "parentId": feature_ids.get(parent_by_child.get(logical)),
                "childrenIds": [
                    feature_ids[child]
                    for child in children_by_parent.get(logical, [])
                    if child in feature_ids
                ],
                "scenarios": [
                    scenario_detail(scenario)
                    for scenario in scenario_by_feature.get(logical, [])
                ],
                "scope": (
                    scope_detail(scope_by_feature[logical])
                    if logical in scope_by_feature
                    else None
                ),
                "confirmationStatus": feature.get("confirmation_status"),
                "updatedAt": stamp,
            }
        )
    object_details = []
    for obj in objects:
        object_details.append(
            {
                "kind": "business_object",
                "logicalUuid": obj.get("logical_uuid"),
                "businessObjectId": object_ids[obj["logical_uuid"]],
                "businessObjectName": obj.get("name", ""),
                "businessObjectDescription": obj.get("description", ""),
                "businessObjectAttributes": [
                    {
                        "kind": "business_object_attribute",
                        "logicalUuid": attribute.get("logical_uuid"),
                        "businessObjectAttributeId": index + 1,
                        "businessObjectAttributeName": attribute.get("name", ""),
                        "businessObjectAttributeDescription": attribute.get(
                            "description", ""
                        ),
                        "businessObjectAttributeType": attribute.get(
                            "data_type", ""
                        ),
                        "businessObjectAttributeExample": attribute.get(
                            "example", ""
                        ),
                        "confirmationStatus": attribute.get(
                            "confirmation_status"
                        ),
                        "updatedAt": stamp,
                    }
                    for index, attribute in enumerate(obj.get("attributes", []))
                ],
                "confirmationStatus": obj.get("confirmation_status"),
                "updatedAt": stamp,
            }
        )
    flow_details = []
    for flow in flows:
        steps = []
        for step in flow.get("steps", []):
            steps.append(
                {
                    "kind": "flow_step",
                    "logicalUuid": step.get("logical_uuid"),
                    "stepId": step_ids[step["logical_uuid"]],
                    "stepName": step.get("name", ""),
                    "stepDescription": step.get("description", ""),
                    "stepType": step.get("step_type", ""),
                    "position": step.get("position", 0),
                    "actorIds": [
                        actor_ids[actor_uuid]
                        for actor_uuid in step.get("actor_logical_uuids", [])
                        if actor_uuid in actor_ids
                    ],
                    "inputBusinessObjectIds": [
                        object_ids[obj_uuid]
                        for obj_uuid in step.get(
                            "input_business_object_logical_uuids", []
                        )
                        if obj_uuid in object_ids
                    ],
                    "outputBusinessObjectIds": [
                        object_ids[obj_uuid]
                        for obj_uuid in step.get(
                            "output_business_object_logical_uuids", []
                        )
                        if obj_uuid in object_ids
                    ],
                    "confirmationStatus": step.get("confirmation_status"),
                    "updatedAt": stamp,
                }
            )
        transitions = []
        for transition in flow.get("transitions", []):
            transitions.append(
                {
                    "kind": "flow_transition",
                    "logicalUuid": transition.get("logical_uuid"),
                    "transitionId": transition_ids[
                        transition["logical_uuid"]
                    ],
                    "sourceStepId": step_ids.get(
                        transition.get("source_step_logical_uuid")
                    ),
                    "targetStepId": step_ids.get(
                        transition.get("target_step_logical_uuid")
                    ),
                    "label": transition.get("label", ""),
                    "conditionText": transition.get("condition_text", ""),
                    "isDefault": bool(transition.get("is_default", False)),
                    "position": transition.get("position", 0),
                    "semanticTags": transition.get("semantic_tags", []),
                    "ruleIds": sorted(
                        rule_ids.get(link.get("rule_logical_uuid"), 0)
                        for link in links
                        if link.get("target_kind") == "flow_transition"
                        and link.get("target_logical_uuid")
                        == transition.get("logical_uuid")
                        and rule_ids.get(link.get("rule_logical_uuid"))
                    ),
                    "origin": transition.get("origin", "manual"),
                    "confirmationStatus": transition.get(
                        "confirmation_status"
                    ),
                    "updatedAt": stamp,
                }
            )
        flow_details.append(
            {
                "kind": "flow",
                "logicalUuid": flow.get("logical_uuid"),
                "flowId": flow_ids[flow["logical_uuid"]],
                "flowName": flow.get("name", ""),
                "flowDescription": flow.get("description", ""),
                "featureIds": [
                    feature_ids[feature_uuid]
                    for feature_uuid in flow.get(
                        "feature_logical_uuids", []
                    )
                    if feature_uuid in feature_ids
                ],
                "flowSteps": steps,
                "transitions": transitions,
                "confirmationStatus": flow.get("confirmation_status"),
                "updatedAt": stamp,
            }
        )
    rule_details = []
    for rule in rules:
        rule_details.append(
            {
                "kind": "domain_rule",
                "logicalUuid": rule.get("logical_uuid"),
                "ruleId": rule_ids[rule["logical_uuid"]],
                "id": rule_ids[rule["logical_uuid"]],
                "parentRuleId": rule_ids.get(
                    rule.get("parent_rule_logical_uuid")
                ),
                "title": rule.get("title", ""),
                "statement": rule.get("statement", ""),
                "origin": rule.get("origin", "manual"),
                "confirmationStatus": rule.get(
                    "confirmation_status", "needs_confirmation"
                ),
                "links": [
                    {
                        "id": index + 1,
                        "logicalUuid": link.get("logical_uuid"),
                        "ruleId": rule_ids[rule["logical_uuid"]],
                        "targetKind": link.get("target_kind", ""),
                        "targetLogicalUuid": link.get(
                            "target_logical_uuid", ""
                        ),
                        "linkPurpose": link.get("link_purpose", "applies_to"),
                        "contextText": link.get("context_text", ""),
                        "createdAt": stamp,
                        "updatedAt": stamp,
                    }
                    for index, link in enumerate(
                        link
                        for link in links
                        if link.get("rule_logical_uuid")
                        == rule.get("logical_uuid")
                    )
                ],
                "childRuleIds": [
                    rule_ids[child["logical_uuid"]]
                    for child in rules
                    if child.get("parent_rule_logical_uuid")
                    == rule.get("logical_uuid")
                ],
                "createdAt": stamp,
                "updatedAt": stamp,
            }
        )
    return {
        "kind": "requirement_space",
        "projectId": project.public_id,
        "projectName": project.name,
        "projectDescription": project.description,
        "userRequirements": metadata.get("user_requirements", "") or "",
        "perceptionSlot": None,
        "actors": actor_details,
        "features": feature_details,
        "businessObjects": object_details,
        "flows": flow_details,
        "domainRules": rule_details,
        "kanoStatus": metadata.get("kano_status", "missing") or "missing",
        "unlockedStages": [item for item in str(unlocked).split(",") if item],
        "unresolvedGates": [],
        "statusCode": "not_started",
        "status": "",
        "issueCount": 0,
        "currentUserRole": None,
        "membersSummary": [],
        "readRef": read_ref.model_dump(mode="json"),
    }


@router.get(
    "/{project_id}",
    response_model=ProjectDetailResponse | HistoricalProjectDetailResponse,
)
async def get_project_detail(
    project_id: str,
    request: Request,
    branch: str | None = Query(None),
    ref: str | None = Query(
        None,
        description="ReadRef: commit:<id>, branch:<id> or workspace:<id>",
    ),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        parsed_ref = _parse_explicit_read_ref(ref)
        if parsed_ref is not None and parsed_ref[0] == "workspace":
            branch = parsed_ref[1]
        elif parsed_ref is not None:
            from fastapi.responses import JSONResponse

            from backend.api.modules.version_control.public import resolve_state

            state, read_ref = await session.run_sync(
                lambda s: resolve_state(
                    s, owned_project.id, f"{parsed_ref[0]}:{parsed_ref[1]}"
                )
            )
            return JSONResponse(
                content=_readref_historical_content(
                    owned_project, state, read_ref
                )
            )
        detail = await project_service.get_project_detail(
            project_id=owned_project.id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
        )
        cache_key = f"project_member:{project_id}:{user.id}"
        cached = getattr(request.state, cache_key, None)
        if cached:
            detail.current_user_role = cached[1].role
        from backend.api.modules.version_control.public import (
            resolve_branch_context,
            resolve_state,
        )

        branch_obj, _workspace, _permissions = await session.run_sync(
            lambda s: resolve_branch_context(
                s, owned_project.id, branch, user.id
            )
        )
        if branch_obj is not None:
            _state, ref = await session.run_sync(
                lambda s: resolve_state(
                    s, owned_project.id, f"workspace:{branch_obj.public_id}"
                )
            )
            detail.read_ref = ref.model_dump(mode="json")
        from fastapi.responses import JSONResponse

        return JSONResponse(
            content=_localize_timestamps(
                detail.model_dump(mode="python", by_alias=True)
            )
        )
    except (ValueError, PermissionError) as error:
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)
    except Exception as error:
        from backend.api.modules.version_control.public import (
            BranchNotFoundError,
            CommitNotFoundError,
            InvalidDiffRefError,
        )

        if isinstance(error, CommitNotFoundError | BranchNotFoundError):
            raise HTTPException(status_code=404, detail=str(error))
        if isinstance(error, InvalidDiffRefError):
            raise HTTPException(status_code=400, detail=str(error))
        raise


@router.get(
    "/{project_id}/hydrate",
    response_model=WorkspaceHydrationResponse,
)
async def get_workspace_hydration(
    project_id: str,
    request: Request,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        hydration = await project_service.get_workspace_hydration(
            project_id=owned_project.id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
        )
        cache_key = f"project_member:{project_id}:{user.id}"
        cached = getattr(request.state, cache_key, None)
        if cached and hydration.project_detail:
            hydration.project_detail.current_user_role = cached[1].role
        return hydration
    except (ValueError, PermissionError) as error:
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)



async def _ensure_stream_authorized(
    session: AsyncSession,
    *,
    project_id: int,
    user_id: int,
    access_token: str | None,
) -> None:
    """复用共同授权解析检查持续流；失败统一转成 PermissionError。"""
    from authlib.oauth2.rfc6750.errors import InvalidTokenError
    from sqlalchemy import select

    from backend.api.modules.auth_account import (
        public as auth_account_public,
    )
    from backend.application.errors import ApplicationError
    from backend.database.model import ProjectMemberModel

    current_user = await session.get(UserModel, user_id)
    if current_user is None or not current_user.is_active:
        raise PermissionError("account_disabled")
    if access_token is not None:
        try:
            await auth_account_public.resolve_bearer_token(
                session, access_token
            )
        except (ApplicationError, InvalidTokenError):
            raise PermissionError("delegation_revoked")
    member = await session.scalar(
        select(ProjectMemberModel).where(
            ProjectMemberModel.project_id == project_id,
            ProjectMemberModel.user_id == user_id,
            ProjectMemberModel.status == "active",
        )
    )
    if member is None:
        project_db = await session.get(ProjectModel, project_id)
        if project_db is None or project_db.owner_user_id != user_id:
            raise PermissionError("membership_revoked")


@router.get("/{project_id}/events")
async def stream_project_events(
    request: Request,
    project_id: str,
    branch: str | None = Query(None),
    after: str | None = Query(None),
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    """Authorized SSE stream; activity/event hints only, consumers re-read formal APIs."""
    import asyncio
    import json

    from fastapi.responses import StreamingResponse

    from backend.api.modules.project_lifecycle.application.project_service import (
        ActivityCursorExpired,
    )
    from backend.database.database import AsyncSessionLocal

    requested_cursor = after if after is not None else last_event_id
    expired = False
    try:
        ready = await project_service.get_sync_ready(
            project_id=owned_project.id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
            after=requested_cursor,
        )
    except ActivityCursorExpired:
        expired = True
        ready = await project_service.get_sync_ready(
            project_id=owned_project.id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
            after=None,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    stream_project_id = owned_project.id
    stream_user_id = user.id
    stream_access_token = getattr(request.state, "oauth_access_token", None)

    async def event_stream():
        try:
            yield ": connected\n\n"
            if expired:
                notice = {
                    "reason": "cursor_expired",
                    "cursor": ready.cursor,
                    "modelRevision": ready.model_revision,
                    "reloadRequired": True,
                }
                yield f"event: cursor_expired\ndata: {json.dumps(notice, ensure_ascii=False)}\n\n"
                return
            yield (
                "event: ready\n"
                f"data: {json.dumps(ready.model_dump(mode='json', by_alias=True), ensure_ascii=False)}\n\n"
            )
            cursor = ready.cursor
            revision = ready.model_revision
            idle = 0
            while True:
                await asyncio.sleep(1.0)
                poll = AsyncSessionLocal()
                try:
                    await _ensure_stream_authorized(
                        poll,
                        project_id=stream_project_id,
                        user_id=stream_user_id,
                        access_token=stream_access_token,
                    )
                    feed = await project_service.list_activity_since(
                        project_id=stream_project_id,
                        session=poll,
                        branch_ref=ready.branch_ref,
                        user_id=stream_user_id,
                        after=cursor,
                    )
                except PermissionError:
                    notice = {
                        "reason": "forbidden",
                        "cursor": cursor,
                        "modelRevision": revision,
                        "reloadRequired": True,
                    }
                    yield f"event: revoked\ndata: {json.dumps(notice, ensure_ascii=False)}\n\n"
                    return
                except ActivityCursorExpired:
                    notice = {
                        "reason": "cursor_expired",
                        "cursor": cursor,
                        "modelRevision": revision,
                        "reloadRequired": True,
                    }
                    yield f"event: cursor_expired\ndata: {json.dumps(notice, ensure_ascii=False)}\n\n"
                    return
                except ValueError:
                    notice = {
                        "reason": "cursor_expired",
                        "cursor": cursor,
                        "modelRevision": revision,
                        "reloadRequired": True,
                    }
                    yield f"event: cursor_expired\ndata: {json.dumps(notice, ensure_ascii=False)}\n\n"
                    return
                finally:
                    await close_session_safely(poll)
                if feed.events:
                    idle = 0
                    revision = feed.model_revision
                    for event in feed.events:
                        cursor = event.cursor
                        yield (
                            f"id: {cursor}\n"
                            f"event: activity\n"
                            f"data: {json.dumps(event.model_dump(mode='json', by_alias=True), ensure_ascii=False)}\n\n"
                        )
                    yield (
                        "event: cursor\n"
                        f"data: {json.dumps({'cursor': cursor, 'modelRevision': revision}, ensure_ascii=False)}\n\n"
                    )
                else:
                    idle += 1
                    if idle >= 10:
                        idle = 0
                        yield ": heartbeat\n\n"
        finally:
            return

    # The initial authorization/snapshot session is not held for the life of the stream.
    await close_session_safely(session)
    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get(
    "/{project_id}/projection",
    response_model=SharedProjectionResponse,
)
async def get_shared_projection(
    project_id: str,
    branch: str | None = Query(None),
    ref: str | None = Query(None, description="ReadRef"),
    scope: str = Query(
        "full",
        pattern=(
            "^(full|summary|objects|relations|actors|features|feature_relations|"
            "scenarios|business_objects|flows|scopes|domain_rules|rule_links)$"
        ),
    ),
    limit: int | None = Query(None, ge=1, le=500),
    cursor: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    parsed_ref = _parse_explicit_read_ref(ref)
    return await build_shared_projection(
        session=session,
        project=owned_project,
        parsed_ref=parsed_ref,
        branch_ref=branch,
        scope=scope,
        limit=limit,
        cursor=cursor,
        user_id=user.id,
        project_service=project_service,
    )


@router.get(
    "/{project_id}/jobs",
    response_model=JobListResponse,
)
async def list_project_jobs(
    project_id: str,
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    return await project_service.list_job_projections(
        owned_project.id,
        owned_project.public_id,
        user.id,
        session,
    )


@router.get(
    "/{project_id}/jobs/{job_ref}",
    response_model=JobRefResponse,
)
async def get_project_job(
    project_id: str,
    job_ref: str,
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.get_job_projection(
            owned_project.id,
            owned_project.public_id,
            user.id,
            job_ref,
            session,
        )
    except ValueError as error:
        status = 404 if str(error) == "job_not_found" else 400
        raise HTTPException(status_code=status, detail=str(error)) from error


@router.get(
    "/{project_id}/activity",
    response_model=ActivityFeedResponse,
)
async def list_activity_events(
    project_id: str,
    branch: str | None = Query(None),
    after: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.list_activity_events(
            project_id=owned_project.id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
            after=after,
            limit=limit,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


@router.post(
    "/{project_id}/stage-transition",
    response_model=StageTransitionResponse,
)
async def stage_transition(
    project_id: str,
    request: StageTransitionRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    try:
        from backend.api.modules.project_lifecycle.public import (
            transition_project_stage_command,
        )

        return await transition_project_stage_command(
            session=session,
            project_public_id=project_id,
            user_id=user.id,
            action=request.action,
            force=request.force,
            branch_ref=branch,
        )
    except (ValueError, PermissionError) as error:
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)



@router.delete(
    "/{project_id}/perception-slot",
    response_model=PerceptionSlotDeleteResponse,
)
async def delete_perception_slot(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    commit_guard: None = Depends(reject_commit_write),
):
    from backend.api.modules.project_lifecycle.public import (
        delete_perception_slot_command,
    )

    return await delete_perception_slot_command(
        session=session,
        project_public_id=project_id,
        user_id=user.id,
        branch_ref=branch,
    )


@router.delete(
    "/{project_id}",
    response_model=ProjectDeleteResponse,
)
async def delete_project(
    project_id: str,
    owned_project: ProjectModel = Depends(require_project_owner),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.delete_project(
            project_id=owned_project.id,
            session=session,
        )
    except ValueError as error:
        if str(error) == "project_not_found":
            raise HTTPException(
                status_code=404,
                detail="project_not_found",
            )
        raise

@router.put(
    "/{project_id}",
    response_model=ProjectUpdateResponse,
)
async def update_project(
    project_id: str,
    request: ProjectUpdateRequest,
    owned_project: ProjectModel = Depends(require_owned_project),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.update_project(
            project_id=owned_project.id,
            name=request.name,
            description=request.description,
            session=session,
        )
    except ValueError as error:
        if str(error) == "project_not_found":
            raise HTTPException(
                status_code=404,
                detail="project_not_found",
            )
        raise

@router.get(
    "/{project_id}/export/json",
    response_model=ProjectDetailResponse | HistoricalProjectDetailResponse,
)
async def export_project_json(
    project_id: str,
    branch: str | None = Query(None),
    ref: str | None = Query(
        None,
        description="ReadRef: commit:<id>, branch:<id> or workspace:<id>",
    ),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    project: ProjectModel = Depends(require_project_member),
):
    from fastapi.responses import JSONResponse

    parsed_ref = _parse_explicit_read_ref(ref)
    payload, filename = await build_project_json_export(
        session=session,
        project=project,
        parsed_ref=parsed_ref,
        branch_ref=branch,
        user_id=user.id,
        project_service=project_service,
    )
    return JSONResponse(
        content=payload,
        headers={"Content-Disposition": _spl_attachment_disposition(filename)},
    )

@router.get(
    "/{project_id}/export/markdown",
    response_class=PlainTextResponse,
)
async def export_project_markdown(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    project: ProjectModel = Depends(require_project_member),
):
    import re

    from backend.api.modules.version_control.public import (
        resolve_branch_context,
    )
    branch_obj, _ws_obj, _perms = await session.run_sync(
        lambda s: resolve_branch_context(s, project.id, branch, user.id)
    )
    try:
        # Markdown 是纯序列化读取，不调用模型；只解析内容语言，不要求模型配置。
        async with content_locale_context(user, session, project_id=project.id):
            md_text = await project_service.export_project_markdown(
                project_id=project.id,
                session=session,
                branch_ref=branch_obj.name if branch_obj else None,
                user_id=user.id,
            )
        safe_name = re.sub(r'[\\/*?:"<>|]', "", project.name or "").strip() or "requirement-space"
        safe_branch = re.sub(r'[\\/*?:"<>|]', "_", branch_obj.name if branch_obj else "main")
        commit_short = branch_obj.head_commit.public_id[:7] if (branch_obj and branch_obj.head_commit) else "head"
        filename = f"{safe_name}_{safe_branch}_{commit_short}.md"

        return PlainTextResponse(
            content=md_text,
            headers={"Content-Disposition": _spl_attachment_disposition(filename)}
        )
    except ValueError as error:
        if str(error) == "project_not_found":
            raise HTTPException(
                status_code=404,
                detail="project_not_found",
            )
        raise

@router.get(
    "/{project_id}/export/spl/syntax",
    response_class=PlainTextResponse,
)
async def export_project_spl_syntax(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    project: ProjectModel = Depends(require_project_member),
):
    import re

    from backend.api.modules.version_control.public import (
        resolve_branch_context,
    )
    branch_obj, _ws_obj, _perms = await session.run_sync(
        lambda s: resolve_branch_context(s, project.id, branch, user.id)
    )
    try:
        spl_text = await project_service.export_project_spl_syntax(
            project_id=project.id,
            session=session,
            content_locale=resolve_effective_locale(
                project.content_locale,
                user.preferred_locale,
            )[0],
            branch_ref=branch_obj.name if branch_obj else None,
            user_id=user.id,
        )
        safe_name = re.sub(r'[\\/*?:"<>|]', "", project.name or "").strip() or "requirement-space"
        safe_branch = re.sub(r'[\\/*?:"<>|]', "_", branch_obj.name if branch_obj else "main")
        commit_short = branch_obj.head_commit.public_id[:7] if (branch_obj and branch_obj.head_commit) else "head"
        filename = f"{safe_name}_{safe_branch}_{commit_short}-syntax.spl"
        return PlainTextResponse(
            content=spl_text,
            headers={
                "Content-Disposition": _spl_attachment_disposition(filename)
            }
        )
    except ValueError as error:
        err_msg = str(error)
        if err_msg == "project_not_found":
            raise HTTPException(status_code=404, detail="project_not_found")
        if err_msg == "spl_export_skill_unavailable":
            raise HTTPException(status_code=503, detail="spl_export_skill_unavailable")
        if err_msg == "spl_export_invalid_skill_output":
            raise HTTPException(status_code=500, detail="spl_export_invalid_skill_output")
        raise

@router.get(
    "/{project_id}/export/spl/semantic",
    response_class=PlainTextResponse,
)
async def export_project_spl_semantic(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    project: ProjectModel = Depends(require_project_member),
):
    import os
    import re
    if os.getenv("SPL_SEMANTIC_EXPORT_ENABLED", "true").lower() == "false":
        raise HTTPException(status_code=400, detail="spl_export_semantic_disabled")

    from backend.api.modules.version_control.public import (
        resolve_branch_context,
    )
    branch_obj, _ws_obj, _perms = await session.run_sync(
        lambda s: resolve_branch_context(s, project.id, branch, user.id)
    )

    try:
        async with llm_context_manager(user, session, project_id=project.id) as llm_ctx:
            spl_text = await project_service.export_project_spl_semantic(
                project_id=project.id,
                session=session,
                llm_ctx=llm_ctx,
                branch_ref=branch_obj.name if branch_obj else None,
                user_id=user.id,
            )
        safe_name = re.sub(r'[\\/*?:"<>|]', "", project.name or "").strip() or "requirement-space"
        safe_branch = re.sub(r'[\\/*?:"<>|]', "_", branch_obj.name if branch_obj else "main")
        commit_short = branch_obj.head_commit.public_id[:7] if (branch_obj and branch_obj.head_commit) else "head"
        filename = f"{safe_name}_{safe_branch}_{commit_short}-semantic.spl"
        return PlainTextResponse(
            content=spl_text,
            headers={
                "Content-Disposition": _spl_attachment_disposition(filename)
            }
        )
    except ValueError as error:
        err_msg = str(error)
        if err_msg == "project_not_found":
            raise HTTPException(status_code=404, detail="project_not_found")
        if err_msg == "spl_export_skill_unavailable":
            raise HTTPException(status_code=503, detail="spl_export_skill_unavailable")
        if err_msg == "spl_export_invalid_skill_output":
            raise HTTPException(status_code=500, detail="spl_export_invalid_skill_output")
        if err_msg == "spl_export_timeout":
            raise HTTPException(status_code=504, detail="spl_export_timeout")
        if err_msg == "spl_export_semantic_disabled":
            raise HTTPException(status_code=400, detail="spl_export_semantic_disabled")
        raise

@router.post(
    "/{project_id}/impact-preview",
    response_model=ScopeImpactPreviewResponse,
)
async def preview_scope_impact(
    project_id: str,
    request: ScopeImpactPreviewRequest,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.preview_scope_impact(
            project_id=owned_project.id,
            feature_id=request.feature_id,
            next_status=request.next_status,
            session=session,
            branch_ref=branch,
            user_id=user.id,
        )
    except ValueError as error:
        if str(error) == "project_not_found":
            raise HTTPException(
                status_code=404,
                detail="project_not_found",
            )
        if str(error) == "feature_not_found":
            raise HTTPException(
                status_code=404,
                detail="feature_not_found",
            )
        raise


@router.get(
    "/{project_id}/stage-progress",
    response_model=StageProgressResponse,
)
async def get_stage_progress(
    project_id: str,
    branch: str | None = Query(None),
    user: UserModel = Depends(get_current_user),
    owned_project: ProjectModel = Depends(require_project_member),
    session: AsyncSession = Depends(get_session),
):
    try:
        return await project_service.get_stage_progress(
            project_id=owned_project.id,
            public_project_id=project_id,
            session=session,
            branch_ref=branch,
            user_id=user.id,
        )
    except (ValueError, PermissionError) as error:
        from backend.api.dependencies.version_control import map_branch_error
        raise map_branch_error(error)
