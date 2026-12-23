import json
import logging
import os
import socket
from contextlib import asynccontextmanager
from types import SimpleNamespace

# Set a global default socket timeout of 5.0 seconds to prevent any connection or SSL handshake from hanging.
socket.setdefaulttimeout(5.0)

from backend.core.logging import (
    clear_log_context,
    configure_logging,
    get_logger,
    log_event,
    sanitize_message,
    set_log_context,
)
from backend.core.logging.events import (
    GLOBAL_EXCEPTION_CAUGHT,
    HTTP_EXCEPTION_CAUGHT,
    HTTP_REQUEST_COMPLETED,
)

configure_logging()

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from backend.application.errors import ApplicationError
from backend.api.dependencies.operations import OperationReplay
from backend.api.dependencies.project_access import require_project_member
from backend.api.modules.ai_interaction.ai_add.routes import (
    draft_router as ai_object_generation_draft_router,
    router as ai_add_session_router,
)
from backend.api.modules.ai_interaction.ai_explain.routes import (
    router as ai_explain_router,
)
from backend.api.modules.auth_account.routes.auth import (
    router as auth_router,
)
from backend.api.modules.auth_account.routes.llm_config import (
    router as account_router,
)
from backend.api.modules.auth_account.routes.oauth import (
    api_router as oauth_api_router,
    router as oauth_router,
)
from backend.api.modules.auth_account.routes.preferences import (
    router as preferences_router,
)
from backend.api.modules.collaboration.routes.notifications import (
    router as notifications_router,
)
from backend.api.modules.collaboration.routes.tasks import (
    me_router as user_tasks_router,
    router as collaboration_tasks_router,
    summary_router as collaboration_summary_router,
)
from backend.api.modules.decision_workflow.choice_group.routes import (
    router as choice_router,
)
from backend.api.modules.diagnosis_quality.finding.routes import (
    router as finding_router,
)
from backend.api.modules.diagnosis_quality.issue_repair.resolution_routes import (
    router as issue_router,
)
from backend.api.modules.diagnosis_quality.issue_repair.routes import (
    router as issue_repair_draft_router,
)
from backend.api.modules.diagnosis_quality.next_suggestion.routes import (
    router as next_suggestion_router,
)
from backend.api.modules.diagnosis_quality.perception.routes import (
    router as perception_slot_filling_router,
)
from backend.api.modules.diagnosis_quality.quality_metrics.routes import (
    router as quality_metrics_router,
)
from backend.api.modules.preview_convergence.routes.prototype import (
    router as prototype_generation_router,
)
from backend.api.modules.preview_convergence.routes.shadow_preview import (
    router as preview_shadow_router,
)
from backend.api.modules.project_configuration.routes import (
    router as project_configuration_router,
)
from backend.api.modules.project_knowledge.routes import (
    config_router as project_knowledge_config_router,
    router as project_knowledge_router,
)
from backend.api.modules.project_lifecycle.routes.blank import (
    router as blank_project_router,
)
from backend.api.modules.project_lifecycle.routes.creation import (
    router as project_creation_router,
)
from backend.api.modules.project_lifecycle.routes.creation_choice import (
    router as project_creation_choice_router,
)
from backend.api.modules.project_lifecycle.routes.interview import (
    router as project_interview_router,
)
from backend.api.modules.project_lifecycle.routes.llm_config import (
    router as project_llm_config_router,
)
from backend.api.modules.project_lifecycle.routes.members import (
    router as project_members_router,
)
from backend.api.modules.project_lifecycle.routes.project import (
    router as project_router,
)
from backend.api.modules.project_lifecycle.routes.capabilities import (
    router as capabilities_router,
)
from backend.api.modules.project_lifecycle.routes.requirements import (
    router as project_requirements_router,
)
from backend.api.modules.requirements_core.actor.routes import (
    generation_router as actor_generation_router,
    router as actor_router,
)
from backend.api.modules.requirements_core.business_object.routes import (
    router as business_object_router,
)
from backend.api.modules.requirements_core.domain_rule.routes import (
    router as domain_rule_router,
)
from backend.api.modules.requirements_core.feature.routes import (
    generation_router as feature_generation_router,
    router as feature_router,
)
from backend.api.modules.requirements_core.flow.routes import (
    generation_router as flow_generation_router,
    router as flow_router,
)
from backend.api.modules.requirements_core.flow_refinement.public import (
    flow_refinement_router,
)
from backend.api.modules.requirements_core.node_status.routes import (
    router as node_status_router,
)
from backend.api.modules.requirements_core.ports import set_notifier
from backend.api.modules.requirements_core.scenario.routes import (
    ac_generation_router as acceptance_criteria_generation_router,
    generation_router as scenario_generation_router,
    router as scenario_router,
)
from backend.api.modules.requirements_core.scope.routes import (
    generation_router as scope_generation_router,
    project_scope_router as project_scope_router,
    router as scope_router,
)
from backend.api.modules.version_control.commit_routes import (
    router as version_control_commit_router,
)
from backend.api.modules.version_control.diff_routes import (
    router as version_control_diff_router,
)
from backend.api.modules.version_control.merge_routes import (
    router as version_control_merge_router,
)
from backend.api.modules.version_control.policy_routes import (
    router as version_control_policy_router,
)
from backend.api.modules.version_control.routes import (
    router as version_control_branch_router,
)
from backend.database.database import close_session_safely, init_db


class PerceptionStaleNotifier:
    async def mark_stale(
        self,
        project_id: int,
        stages: set[str],
        session,
        workspace_id: int,
        perception_kinds: set[str] | None = None,
        clear_active_slot: bool = True,
        changed_targets: list[tuple[str, str]] | None = None,
    ) -> None:
        from backend.api.modules.diagnosis_quality.public import (
            mark_perception_jobs_stale,
        )
        await mark_perception_jobs_stale(
            project_id=project_id,
            stages=stages,
            session=session,
            workspace_id=workspace_id,
            perception_kinds=perception_kinds,
            clear_active_slot=clear_active_slot,
        )


logger = get_logger("backend.main")


class ConcreteGenerationDraftCreator:
    async def create_scenario_draft(
        self,
        project_id: int,
        feature_id: int,
        actor_id: int,
        session,
    ) -> dict:
        from backend.api.modules.requirements_core.public import ScenarioGenerationService
        return await ScenarioGenerationService().create_pair_draft(
            project_id=project_id,
            feature_id=feature_id,
            actor_id=actor_id,
            session=session,
        )

    async def create_ac_draft(
        self,
        project_id: int,
        scenario_id: int,
        session,
    ) -> dict:
        from backend.api.modules.requirements_core.public import AcceptanceCriteriaGenerationService
        return await AcceptanceCriteriaGenerationService().create_single_draft(
            project_id=project_id,
            scenario_id=scenario_id,
            session=session,
        )

    async def create_scope_draft(
        self,
        project_id: int,
        session,
    ) -> dict:
        from backend.api.modules.requirements_core.public import ScopeGenerationService
        return await ScopeGenerationService().create_draft(
            project_id=project_id,
            session=session,
        )


@asynccontextmanager
async def lifespan(fast_api: FastAPI):
    from backend.api.bootstrap import bootstrap_services
    registry = bootstrap_services()
    try:
        logger.info("Starting database initialization...")
        await init_db()
        logger.info("Database initialization completed successfully.")
        from backend.application.job_recovery import recover_interrupted_jobs
        from backend.database.database import AsyncSessionLocal

        recovered = await recover_interrupted_jobs(AsyncSessionLocal)
        if any(recovered.values()):
            logger.warning("Recovered interrupted jobs after restart: %s", recovered)
    except Exception as e:
        logger.exception("CRITICAL: Database initialization failed during lifespan startup!")
        raise e

    set_notifier(PerceptionStaleNotifier())

    from backend.api.bootstrap import register_choice_adapters
    from backend.api.modules.decision_workflow.ports.ports import ChoiceAdapterRegistry
    register_choice_adapters(ChoiceAdapterRegistry())

    # Blocker 2: Register ports
    from backend.api.modules.decision_workflow.public import GenerationChoiceService
    from backend.core.issue_resolution.ports import (
        set_choice_group_creator,
        set_choice_group_settings,
        set_generation_draft_creator,
    )
    choice_service = GenerationChoiceService()
    set_choice_group_creator(choice_service)
    set_choice_group_settings(choice_service.settings)
    set_generation_draft_creator(ConcreteGenerationDraftCreator())

    logger.info(
        "RequirementSpace generation backend: %s; scope service: %s.%s",
        registry.generation_backend,
        type(registry.scope_generation_service).__module__,
        type(registry.scope_generation_service).__name__,
    )
    from backend.mcp.server import mcp_lifespan

    async with mcp_lifespan():
        yield
    # 【应用关闭时执行】（可选）
    # await close_db()

from backend.api.dependencies.actor_context import get_actor_context

app = FastAPI(
    title="Requirement Space Workbench API",
    lifespan=lifespan,  # 绑定生命周期
    dependencies=[Depends(get_actor_context)]
)

# CORS 跨域配置
from backend.core.config import ENV

allowed_origins_str = os.getenv("ALLOWED_ORIGINS", "").strip()
if allowed_origins_str:
    # 自动剔除末尾的斜杠，防止由于格式不一致导致浏览器 CORS 拦截
    origins = [origin.strip().rstrip("/") for origin in allowed_origins_str.split(",") if origin.strip()]
else:
    if ENV == "production":
        origins = []
    else:
        origins = ["http://localhost:3000", "http://127.0.0.1:3000"]

if ENV == "production":
    if not origins or "*" in origins:
        raise ValueError(
            "CRITICAL CONFIG ERROR: ALLOWED_ORIGINS must be configured explicitly in production "
            "and cannot contain '*' when cookies are used for credentials."
        )
    allow_credentials = True
else:
    allow_credentials = True
    if "*" in origins:
        allow_credentials = False




def _content_type(headers) -> str | None:
    for key, value in headers:
        if key.lower() == b"content-type":
            return value.decode("latin-1")
    return None


async def _send_json(send, status_code: int, content) -> None:
    body = json.dumps(content, ensure_ascii=False).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


def _with_revision_header(headers, operation, status_code: int):
    filtered = [
        (key, value) for key, value in headers if key.lower() != b"x-model-revision"
    ]
    if status_code < 400 and operation.model_revision is not None:
        filtered.append(
            (b"x-model-revision", str(operation.model_revision).encode("ascii"))
        )
    return filtered


async def _send_error(
    send, error: ApplicationError, operation, request_id: str | None = None
) -> None:
    if error.status_code >= 500:
        safe_content = _safe_write_contention_content(error, request_id or "")
        if safe_content is not None:
            content = safe_content
        else:
            content = {
                "detail": "Internal Server Error",
                "request_id": request_id,
                "message": "An unhandled exception occurred in the backend.",
            }
    else:
        content = {"detail": error.detail}
    body = json.dumps(content, ensure_ascii=False).encode("utf-8")
    headers = _with_revision_header(
        [
            (b"content-type", b"application/json; charset=utf-8"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
        operation,
        error.status_code,
    )
    if request_id:
        headers.append((b"x-request-id", request_id.encode("ascii")))
    await send(
        {"type": "http.response.start", "status": error.status_code, "headers": headers}
    )
    await send({"type": "http.response.body", "body": body, "more_body": False})


class OperationCommitMiddleware:
    """在响应发出前完成业务提交。

    普通写请求在 ``http.response.start`` 之前提交（4xx 回滚），失败映射为明确错误，
    客户端不会先收到成功响应；需要回放完整响应体的幂等请求缓冲到提交完成后再发送。
    业务协议本身仍在 Session 提交边界内，这里只决定提交时机与传输结果。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        state = {
            "operation": None,
            "capture": False,
            "started": False,
            "replaced": False,
            "messages": [],
            "request_id": scope.get("state", {}).get("request_id"),
        }

        async def send_downstream(message):
            if state["replaced"]:
                return
            if message["type"] == "http.response.start" and not state["started"]:
                state["started"] = True
                # 操作上下文由请求依赖在响应生成前建立，这里才拿得到。
                operation = scope.get("state", {}).get("operation")
                state["operation"] = operation
                if operation is None or not operation.mutable:
                    await send(message)
                    return
                state["capture"] = bool(operation.defer_commit)
                if state["capture"]:
                    state["messages"].append(message)
                    return
                await self._commit(operation, message["status"], send, state)
                if state["replaced"]:
                    return
                await send(
                    {
                        **message,
                        "headers": _with_revision_header(
                            message.get("headers", []), operation, message["status"]
                        ),
                    }
                )
                return
            if state["capture"] and message["type"] == "http.response.body":
                state["messages"].append(message)
                return
            await send(message)

        try:
            await self.app(scope, receive, send_downstream)

            operation = state["operation"]
            if not state["capture"] or not state["started"] or operation is None:
                return

            start = state["messages"][0] if state["messages"] else None
            body = b"".join(
                message.get("body", b"")
                for message in state["messages"][1:]
                if message["type"] == "http.response.body"
            )
            status_code = start["status"] if start is not None else 500
            headers = list(start.get("headers", [])) if start is not None else []
            content_type = _content_type(headers)
            media_type = content_type.split(";", 1)[0].strip() if content_type else None

            operation.response_status = status_code
            operation.response_media_type = media_type
            if status_code < 400:
                operation.response_body = body.decode("utf-8", "replace")

            await self._commit(operation, status_code, send, state)
            if state["replaced"]:
                return

            await send(
                {
                    "type": "http.response.start",
                    "status": status_code,
                    "headers": _with_revision_header(headers, operation, status_code),
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})
        finally:
            # 写操作会话由提交边界在回滚/提交后关闭；无响应即失败/取消时也在这里收尾，
            # 避免请求依赖在 rollback 进行中再次 close。
            operation = state["operation"] or scope.get("state", {}).get("operation")
            if operation is not None and operation.session is not None:
                await close_session_safely(operation.session)

    @staticmethod
    async def _commit(operation, status_code: int, send, state) -> None:
        session = operation.session
        if session is None:
            return
        try:
            operation.defer_commit = False
            import anyio

            with anyio.CancelScope(shield=True):
                if status_code >= 400:
                    await session.rollback()
                else:
                    await session.commit()
        except OperationReplay as replay:
            state["replaced"] = True
            payload = (
                replay.body.encode("utf-8")
                if isinstance(replay.body, str)
                else replay.body
            )
            replay_operation = SimpleNamespace(
                model_revision=replay.model_revision,
            )
            if replay.status_code == 204:
                # 204 回执只恢复状态与协议头；不得把 MCP 首写登记的结果正文
                # 或长度带到线上，否则下一条 keep-alive 响应会被污染。
                await send(
                    {
                        "type": "http.response.start",
                        "status": replay.status_code,
                        "headers": _with_revision_header(
                            [
                                (
                                    b"content-type",
                                    (replay.media_type or "application/json").encode(
                                        "latin-1"
                                    ),
                                ),
                            ],
                            replay_operation,
                            replay.status_code,
                        ),
                    }
                )
                await send(
                    {"type": "http.response.body", "body": b"", "more_body": False}
                )
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": replay.status_code,
                    "headers": _with_revision_header(
                        [
                            (
                                b"content-type",
                                (replay.media_type or "application/json").encode("latin-1"),
                            ),
                            (b"content-length", str(len(payload)).encode("ascii")),
                        ],
                        replay_operation,
                        replay.status_code,
                    ),
                }
            )
            await send(
                {"type": "http.response.body", "body": payload, "more_body": False}
            )
        except ApplicationError as error:
            state["replaced"] = True
            await _send_error(send, error, operation, state.get("request_id"))
        except Exception:
            state["replaced"] = True
            logger.exception("operation_commit_failed")
            await _send_error(
                send,
                ApplicationError("internal_error", 500, detail="internal_error"),
                operation,
                state.get("request_id"),
            )


app.add_middleware(OperationCommitMiddleware)


app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
    # 浏览器跨域读取修订/游标：不 expose 则前端读不到承诺的版本头。
    expose_headers=["X-Model-Revision", "X-Activity-Cursor"],
)

import traceback

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.core.llm_context import is_web_request_ctx
from backend.core.llm_locale_validation import LLMContentLocaleMismatchError


def _request_log_path(request: Request) -> str:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if route_path:
        return route_path
    return request.url.path


_SAFE_WRITE_CONTENTION_KEYS = ("code", "retryable", "workspace_id", "current_model_revision")


def _safe_write_contention_content(exc, request_id: str) -> dict | None:
    """Keep only the recognized safe write-contention contract visible to clients.

    Unknown 5xx exceptions stay masked by the callers. This helper never trusts
    arbitrary 5xx detail: it requires the stable code and retryable marker.
    """
    detail = getattr(exc, "detail", None)
    if (
        not isinstance(detail, dict)
        or detail.get("code") != "write_contention"
        or detail.get("retryable") is not True
    ):
        return None
    safe_detail = {
        key: detail[key]
        for key in _SAFE_WRITE_CONTENTION_KEYS
        if key in detail
    }
    return {
        "detail": safe_detail,
        "code": "write_contention",
        "retryable": True,
        "request_id": request_id,
        "message": "write_contention",
    }


@app.middleware("http")
async def web_request_context_middleware(request: Request, call_next):
    import time
    import uuid
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    set_log_context(request_id=request_id)
    token = is_web_request_ctx.set(True)
    started = time.perf_counter()
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        log_event(
            logger,
            logging.INFO,
            "request",
            HTTP_REQUEST_COMPLETED,
            "HTTP request completed",
            method=request.method,
            path=_request_log_path(request),
            status_code=response.status_code,
            duration_ms=int((time.perf_counter() - started) * 1000),
            client_host=request.client.host if request.client else None,
        )
        return response
    finally:
        is_web_request_ctx.reset(token)
        clear_log_context()

@app.exception_handler(LLMContentLocaleMismatchError)
async def llm_content_locale_mismatch_handler(
    request: Request,
    exc: LLMContentLocaleMismatchError,
):
    return JSONResponse(
        status_code=422,
        content={"detail": str(exc)},
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import uuid

    request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
    set_log_context(request_id=request_id)

    # Format raw traceback into string
    tb_str = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))

    # Sanitize traceback to prevent secrets from entering logs
    sanitized_tb = sanitize_message(tb_str)

    log_event(
        logger,
        logging.ERROR,
        "request",
        GLOBAL_EXCEPTION_CAUGHT,
        "Unhandled exception caught by global handler",
        method=request.method,
        path=_request_log_path(request),
        status_code=500,
        error_type=type(exc).__name__,
        sanitized_traceback=sanitized_tb,
    )

    # Get request origin to echo it back in CORS headers
    origin = request.headers.get("origin", "*")
    if origins and "*" not in origins and origin not in origins:
        origin = origins[0] if origins else "*"

    response = JSONResponse(
        status_code=500,
        content={
            "detail": "Internal Server Error",
            "request_id": request_id,
            "message": "An unhandled exception occurred in the backend."
        }
    )

    # Force inject CORS headers to bypass browser blocks on 500 errors
    response.headers["X-Request-ID"] = request_id
    response.headers["Access-Control-Allow-Origin"] = origin
    response.headers["Access-Control-Allow-Credentials"] = "true" if allow_credentials else "false"
    response.headers["Access-Control-Allow-Methods"] = "*"
    response.headers["Access-Control-Allow-Headers"] = "*"
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    import uuid

    if exc.status_code >= 500:
        request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
        set_log_context(request_id=request_id)

        # Log the sanitized detail server-side for diagnostics
        log_event(
            logger,
            logging.ERROR,
            "request",
            HTTP_EXCEPTION_CAUGHT,
            "HTTP exception caught",
            method=request.method,
            path=_request_log_path(request),
            status_code=exc.status_code,
            error_type=type(exc).__name__,
            error_detail=sanitize_message(str(exc.detail)),
        )
        safe_content = _safe_write_contention_content(exc, request_id)
        if safe_content is not None:
            response = JSONResponse(status_code=exc.status_code, content=safe_content)
            origin = request.headers.get("origin", "*")
            if origins and "*" not in origins and origin not in origins:
                origin = origins[0] if origins else "*"
            response.headers["X-Request-ID"] = request_id
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true" if allow_credentials else "false"
            response.headers["Access-Control-Allow-Methods"] = "*"
            response.headers["Access-Control-Allow-Headers"] = "*"
            return response

        # Get request origin to echo it back in CORS headers
        origin = request.headers.get("origin", "*")
        if origins and "*" not in origins and origin not in origins:
            origin = origins[0] if origins else "*"

        # Return a fixed public error response
        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": "Internal Server Error",
                "request_id": request_id,
                "message": "An unhandled exception occurred in the backend."
            }
        )

        # Force inject CORS headers to bypass browser blocks on 500 errors
        response.headers["X-Request-ID"] = request_id
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true" if allow_credentials else "false"
        response.headers["Access-Control-Allow-Methods"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "*"

        return response

    # For < 500 errors, preserve original stable detail and headers
    headers = dict(exc.headers) if exc.headers else {}
    return JSONResponse(
        status_code=exc.status_code,
        headers=headers,
        content={"detail": exc.detail}
    )


@app.exception_handler(OperationReplay)
async def operation_replay_handler(request: Request, exc: OperationReplay):
    return Response(
        content=exc.body,
        status_code=exc.status_code,
        media_type=exc.media_type,
    )


@app.exception_handler(ApplicationError)
async def application_error_handler(request: Request, exc: ApplicationError):
    import uuid

    if exc.status_code >= 500:
        request_id = getattr(request.state, "request_id", None) or str(uuid.uuid4())
        set_log_context(request_id=request_id)

        log_event(
            logger,
            logging.ERROR,
            "request",
            HTTP_EXCEPTION_CAUGHT,
            "HTTP exception caught",
            method=request.method,
            path=_request_log_path(request),
            status_code=exc.status_code,
            error_type=type(exc).__name__,
            error_detail=sanitize_message(str(exc.detail)),
        )
        safe_content = _safe_write_contention_content(exc, request_id)
        if safe_content is not None:
            response = JSONResponse(status_code=exc.status_code, content=safe_content)
            origin = request.headers.get("origin", "*")
            if origins and "*" not in origins and origin not in origins:
                origin = origins[0] if origins else "*"
            response.headers["X-Request-ID"] = request_id
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Credentials"] = "true" if allow_credentials else "false"
            response.headers["Access-Control-Allow-Methods"] = "*"
            response.headers["Access-Control-Allow-Headers"] = "*"
            return response

        origin = request.headers.get("origin", "*")
        if origins and "*" not in origins and origin not in origins:
            origin = origins[0] if origins else "*"

        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": "Internal Server Error",
                "request_id": request_id,
                "message": "An unhandled exception occurred in the backend."
            }
        )

        response.headers["X-Request-ID"] = request_id
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true" if allow_credentials else "false"
        response.headers["Access-Control-Allow-Methods"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "*"

        return response

    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )




from backend.api.dependencies.auth import require_admin
from backend.api.dependencies.llm import get_llm_context
from backend.core.llm_context import LLMRequestContext


@app.get("/api/llm_test")
async def llm_test(
    user=Depends(require_admin),
    llm_ctx: LLMRequestContext = Depends(get_llm_context),
):
    import socket
    from urllib.parse import urlparse

    import httpx

    # Use request-scoped credentials resolved by get_llm_context
    api_url = llm_ctx.api_url.rstrip("/")
    api_key = llm_ctx.api_key
    model = llm_ctx.model_name

    diagnostic_info = {}

    # 1. Config source indicator (no secrets exposed)
    diagnostic_info["config"] = {
        "api_url_configured": bool(api_url),
        "api_key_configured": bool(api_key),
        "model_configured": bool(model),
    }

    # 2. DNS Resolution Test
    try:
        domain = urlparse(api_url).netloc
        if ":" in domain:
            domain = domain.split(":", 1)[0]
        diagnostic_info["dns_host"] = domain
        ips = socket.gethostbyname_ex(domain)
        diagnostic_info["dns_ips"] = ips[2]
        diagnostic_info["dns_status"] = "success"
    except Exception as e:
        diagnostic_info["dns_status"] = "failed"
        diagnostic_info["dns_error"] = str(e)

    # 3. HTTP connection test to main URL
    try:
        async with httpx.AsyncClient(timeout=5.0, trust_env=False) as client:
            res = await client.get(api_url)
        diagnostic_info["root_conn_status"] = "success"
        diagnostic_info["root_conn_code"] = res.status_code
    except Exception as e:
        diagnostic_info["root_conn_status"] = "failed"
        diagnostic_info["root_conn_error"] = f"{type(e).__name__}"

    # 4. Chat Completions Test
    try:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        req_data = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "temperature": 0.0,
        }
        completions_url = f"{api_url}/v1/chat/completions"

        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            res = await client.post(completions_url, json=req_data, headers=headers)

        diagnostic_info["chat_status"] = "success"
        diagnostic_info["chat_code"] = res.status_code
    except Exception as e:
        diagnostic_info["chat_status"] = "failed"
        diagnostic_info["chat_error"] = f"{type(e).__name__}"

    return diagnostic_info


@app.get("/api/health")
async def health_check():
    return {"status": "ok", "message": "Requirement Space Workbench API is running"}


# 注册路由
app.include_router(project_creation_router)
app.include_router(project_creation_choice_router)
app.include_router(blank_project_router)
app.include_router(actor_generation_router)
app.include_router(feature_generation_router)
app.include_router(flow_generation_router)
app.include_router(scenario_generation_router)
app.include_router(acceptance_criteria_generation_router)
app.include_router(scope_generation_router)
app.include_router(finding_router, dependencies=[Depends(require_project_member)])
app.include_router(issue_router, dependencies=[Depends(require_project_member)])
app.include_router(issue_repair_draft_router, dependencies=[Depends(require_project_member)])
app.include_router(quality_metrics_router, dependencies=[Depends(require_project_member)])
app.include_router(next_suggestion_router, dependencies=[Depends(require_project_member)])
app.include_router(perception_slot_filling_router)
app.include_router(actor_router, dependencies=[Depends(require_project_member)])
app.include_router(feature_router, dependencies=[Depends(require_project_member)])
app.include_router(scenario_router, dependencies=[Depends(require_project_member)])
app.include_router(domain_rule_router, dependencies=[Depends(require_project_member)])
app.include_router(business_object_router, dependencies=[Depends(require_project_member)])
app.include_router(flow_router, dependencies=[Depends(require_project_member)])
app.include_router(flow_refinement_router, dependencies=[Depends(require_project_member)])
app.include_router(scope_router, dependencies=[Depends(require_project_member)])
app.include_router(project_scope_router, dependencies=[Depends(require_project_member)])
app.include_router(choice_router)
app.include_router(project_requirements_router, dependencies=[Depends(require_project_member)])
app.include_router(project_router)
app.include_router(capabilities_router)
app.include_router(project_members_router)
app.include_router(project_llm_config_router)
app.include_router(project_configuration_router)
app.include_router(prototype_generation_router, dependencies=[Depends(require_project_member)])
app.include_router(preview_shadow_router, dependencies=[Depends(require_project_member)])
app.include_router(ai_add_session_router)
app.include_router(ai_object_generation_draft_router)
app.include_router(ai_explain_router)
app.include_router(project_interview_router)
app.include_router(node_status_router)
app.include_router(collaboration_summary_router, dependencies=[Depends(require_project_member)])
app.include_router(collaboration_tasks_router, dependencies=[Depends(require_project_member)])
app.include_router(user_tasks_router)
app.include_router(notifications_router)
app.include_router(auth_router)
app.include_router(oauth_router)
app.include_router(oauth_api_router)
app.include_router(preferences_router)
app.include_router(account_router)
app.include_router(project_knowledge_config_router)
app.include_router(project_knowledge_router)
app.include_router(version_control_branch_router, dependencies=[Depends(require_project_member)])
app.include_router(version_control_commit_router, dependencies=[Depends(require_project_member)])
app.include_router(version_control_diff_router, dependencies=[Depends(require_project_member)])
app.include_router(version_control_merge_router, dependencies=[Depends(require_project_member)])
app.include_router(version_control_policy_router, dependencies=[Depends(require_project_member)])

from backend.mcp.server import mount_mcp

mount_mcp(app)
