class BusinessError(Exception):
    """可向调用方返回错误码与安全提示的公共异常。"""

    def __init__(self, code: str, safe_message: str):
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message


class ExpectedBusinessError(BusinessError):
    """保存点回滚后，外层事务可捕获的预期业务拒绝。"""


class AuthRequired(ExpectedBusinessError):
    def __init__(self):
        super().__init__("AUTH_REQUIRED", "请先登录。")


class AccessDenied(ExpectedBusinessError):
    def __init__(self):
        super().__init__("PERMISSION_DENIED", "没有执行此操作的权限。")


class ResourceNotFound(ExpectedBusinessError):
    def __init__(self):
        super().__init__("RESOURCE_NOT_FOUND", "请求的资源不存在。")


class InvalidInput(ExpectedBusinessError):
    def __init__(self, safe_message: str = "输入无效，请检查后重试。"):
        super().__init__("INVALID_INPUT", safe_message)


class StateConflict(ExpectedBusinessError):
    def __init__(self, safe_message: str = "当前状态不允许此操作。"):
        super().__init__("STATE_CONFLICT", safe_message)


class ResourceConflict(ExpectedBusinessError):
    def __init__(self, safe_message: str = "预约发生冲突，请检查后重试。"):
        super().__init__("RESERVATION_CONFLICT", safe_message)


class ServiceUnavailable(BusinessError):
    """服务暂不可用，操作已确认未提交。"""

    def __init__(self):
        super().__init__("SERVICE_UNAVAILABLE", "服务暂时不可用，请稍后重试。")


class CommitOutcomeUnknown(BusinessError):
    """提交结果无法确认，需要先核实当前状态。"""

    def __init__(self):
        super().__init__(
            "COMMIT_OUTCOME_UNKNOWN",
            "操作结果暂时无法确认，请先查询当前状态，不要重复提交。",
        )


class PostCommitError(BusinessError):
    """事务已确认提交，后续处理失败。业务结果及审计仍按已提交处理。"""

    def __init__(self):
        super().__init__(
            "POST_COMMIT_ERROR",
            "操作已提交，但后续处理失败。请不要重复提交。",
        )
