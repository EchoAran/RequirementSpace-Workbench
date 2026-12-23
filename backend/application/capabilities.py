"""公开业务动作码。

HTTP 适配层与直接应用调用共用这里的动作码作为幂等命名空间中的 ``operation_id``。
动作的资源范围、业务载荷与权限解析在 :mod:`backend.application.actions` 单处登记；
未登记动作不能作为可幂等写入入口。
"""

NODE_STATUS_UPDATE = "node_status.update"
NODE_STATUS_BATCH_UPDATE = "node_status.batch_update"
PROJECT_MEMBER_ADD = "member.add"
PROJECT_MEMBER_UPDATE = "member.update"
PROJECT_MEMBER_REMOVE = "member.remove"
CHOICE_ACCEPT = "choice.accept"
CHOICE_REJECT = "choice.reject"
CHOICE_DISCARD = "choice.discard"
CHOICE_GROUP_GENERATE = "choice_group.generate"
CHOICE_OPERATIONS_SUBMIT = "choice.operations.submit"
REQUIREMENT_OPERATIONS_APPLY = "requirement.operations.apply"
