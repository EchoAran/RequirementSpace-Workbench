"""非 HTTP 调用方的显式操作上下文。

测试直接调用应用服务时，最外层动作由调用方声明写入依据：初始化/系统写入显式给出
``write_basis``，内部 helper 不自行兜底，也不绕过 ``mark_model_change`` 的上下文校验。
上下文在动作结束后移除，避免跨动作复用同一操作的修订与待收尾状态。
"""

from __future__ import annotations

from contextlib import contextmanager

from backend.application.operations import (
    WRITE_BASIS_INITIALIZATION,
    WRITE_BASIS_USER,
    system_operation,
)


@contextmanager
def initialization_write(
    db,
    *,
    operation_id: str,
    actor_user_id: int | None = None,
    resource_scope: str = "",
):
    """为一个显式初始化/系统写入动作登记操作上下文。"""
    if db.info.get("operation") is not None:
        raise RuntimeError(f"operation context already registered: {operation_id}")
    operation = system_operation(
        db,
        operation_id=operation_id,
        actor_user_id=actor_user_id,
        resource_scope=resource_scope,
        write_basis=WRITE_BASIS_INITIALIZATION,
    )
    try:
        yield operation
    finally:
        db.info.pop("operation", None)


def create_branch_with_initialization(*args, **kwargs):
    """业务单元/夹具用的种子辅助：显式声明一次初始化上下文后调用分支创建。

    边界说明：本辅助在调用返回时退出上下文，**不覆盖调用方随后的 commit/finalize**，
    因此只用于准备测试数据，不承担共同协议（提交、事件、回执、回滚）的验证职责；
    协议级验证必须使用真实 ``ProtocolAsyncSession`` 在同一外层作用域内完成提交。
    """
    from backend.api.modules.version_control.application.branch_service import create_branch

    db = kwargs.get("db") or args[0]
    project_id = kwargs.get("project_id") or args[1]
    request = kwargs.get("req") or kwargs.get("request") or args[2]
    user_id = kwargs.get("user_id") or (args[3] if len(args) > 3 else None)
    with initialization_write(
        db,
        operation_id="branch.create",
        actor_user_id=user_id,
        resource_scope=f"project={project_id};branch={getattr(request, 'name', '')}",
    ):
        return create_branch(*args, **kwargs)


@contextmanager
def user_write(
    db,
    *,
    operation_id: str,
    actor_user_id: int | None,
    expected_model_revision: int,
    resource_scope: str = "",
):
    """为用户动作显式提供前置修订，语义与 HTTP 写入合同的 X-Model-Revision 一致。"""
    if db.info.get("operation") is not None:
        raise RuntimeError(f"operation context already registered: {operation_id}")
    operation = system_operation(
        db,
        operation_id=operation_id,
        actor_user_id=actor_user_id,
        resource_scope=resource_scope,
        write_basis=WRITE_BASIS_USER,
        expected_model_revision=expected_model_revision,
    )
    try:
        yield operation
    finally:
        db.info.pop("operation", None)
