#
"""服务层异常 → ``DispatchError`` 翻译表。

``Dispatcher.dispatch`` 的兜底分支（``except Exception``）先问这张表：认得出的
异常保留它自己的 ``code`` / ``exit_code``，认不出的才变成 ``CommandFailed``
（``command_error`` + ``SOFTWARE_ERROR``）。

为什么需要它：服务层抛的是 ``AppError`` 家族（自身带协议码与退出码），它们和
``DispatchError`` 是**两棵树**，调度器不翻译就只能退回「未分类」，用户看到
``command 'config.set' raised UnknownSetting: ...`` 这种把异常类名当错误码的
消息。翻译后 IPC 层拿到的是 ``setting_not_found`` 这类真正的协议码
（``IpcRequestService`` 原样转发 ``code`` / ``exit_code``，``albusctl`` 按
``exit_code`` 退出）。

翻译规则只有一条：**已经是 ``DispatchError`` 的原样返回**（handler 显式抛的
用法错误不该被二次包装），``AppError`` 则连码带退出码一起搬过来。
"""

from __future__ import annotations

from albuswall.command.exceptions import DispatchError
from albuswall.core import AppError, ExitCode

__all__ = ["TranslatedFailure", "translate"]


class TranslatedFailure(DispatchError):
    """服务层异常的调度期身位：``code`` / ``exit_code`` 取自原异常。

    类级 ``code`` 留空（``AppError.__init_subclass__`` 因此不会把它登记进
    ``_code_map``），实例属性才携带真正的码——一张表覆盖所有服务异常，而不用为
    每类异常各写一个调度期孪生类。
    """

    def __init__(
            self,
            message: str,
            *,
            code: str = "service_error",
            exit_code: ExitCode = ExitCode.SOFTWARE_ERROR,
            original: BaseException | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = exit_code
        self.original = original


def translate(error: BaseException) -> DispatchError | None:
    """把服务层异常翻译成 ``DispatchError``；认不出返回 ``None``。

    签名就是 ``Dispatcher`` 要的 ``exception_translator``：接一个异常，给一个带码
    的 ``DispatchError`` 或者 ``None``（交给 ``CommandFailed`` 兜底）。
    """
    if isinstance(error, DispatchError):
        return error
    if isinstance(error, AppError):
        return TranslatedFailure(
            str(error),
            code=error.code or "service_error",
            exit_code=error.exit_code,
            original=error,
        )
    return None
