#
""""""

from typing import TypedDict, cast

from albuswall.configue import configclass
from albuswall.configue.bootstrap import CONFIG_FILE_NAME
from albuswall.core import Application, Container
from albuswall.infrastructure.task.protocol import TaskServiceProtocol
from albuswall.infrastructure.task.service import TaskService
from albuswall.log import getLogger

_logger = getLogger(__package__)


# noinspection bad-assignment
@configclass(CONFIG_FILE_NAME, ("task",))
class Config:
    """``[task]`` 段（与旧包 ``ConfigField("task", ...)`` 一一对应）。

    ``root = ConfigField("task", default={})`` 的「确保段存在」不需要了：
    新包 2 层 path + 写入时建段。

    ``int | None`` 字段在旧包 Python 3.10–3.13 上是坏的（``_convert`` 只认
    ``typing.Union``），随本次迁移一并被打进旧包的补丁修好了。
    """

    initial_max_concurrency: int = 10
    min_concurrency: int = 1
    max_concurrency: int | None = None
    process_workers: int | None = None

    cpu_high_threshold: float = 80.0
    cpu_low_threshold: float = 30.0
    mem_high_threshold: float = 85.0
    mem_low_threshold: float = 50.0

    check_interval: float = 5.0
    scheduler_threads: int = 2
    max_queue_size: int = 1000
    submit_timeout: float = 5.0
    low_load_streak: int = 3
    wait_warn_threshold: float = 1.0


# ``[task]`` 段的形状：键 → 配置层按字段声明转换后的值类型。
class _TaskSettings(TypedDict):
    initial_max_concurrency: int
    min_concurrency: int
    max_concurrency: int | None
    process_workers: int | None

    cpu_high_threshold: float
    cpu_low_threshold: float
    mem_high_threshold: float
    mem_low_threshold: float

    check_interval: float
    scheduler_threads: int
    max_queue_size: int
    submit_timeout: float
    low_load_streak: int
    wait_warn_threshold: float


#: ``[task]`` 段的声明默认值（配置不可用时的兜底）。
_DEFAULTS: _TaskSettings = {
    "initial_max_concurrency": 10,
    "min_concurrency": 1,
    "max_concurrency": None,
    "process_workers": None,
    "cpu_high_threshold": 80.0,
    "cpu_low_threshold": 30.0,
    "mem_high_threshold": 85.0,
    "mem_low_threshold": 50.0,
    "check_interval": 5.0,
    "scheduler_threads": 2,
    "max_queue_size": 1000,
    "submit_timeout": 5.0,
    "low_load_streak": 3,
    "wait_warn_threshold": 1.0,
}


def _settings() -> _TaskSettings:
    """``[task]`` 段快照：类级 ``current``（``dict.get`` 语义），缺值退默认。

    ``Config.current`` 的返回类型只有 ``object``（真正的类型由配置层按
    上面的字段声明转换），键集合与值类型都由 :class:`_TaskSettings` 钉住。
    """
    return cast(_TaskSettings, {
        name: Config.current(name, default)
        for name, default in _DEFAULTS.items()
    })


def register_task_service(
        container: Container
) -> None:
    container.register(
        "task_service",
        lambda: TaskService(**_settings()),
        returns=TaskServiceProtocol,
    )

    def _shutdown_task_service() -> None:
        """仅当 TaskService 真的被实例化过时才关闭它。"""
        if not container.has_instance("task_service"):
            _logger.debug("TaskService was never instantiated, skip shutdown.")
            return
        container.get("task_service").shutdown(wait=True)

    # 插到最前：先停任务，再让下游收尾（db 的 on_exit 在之后登记，顺序靠后）
    Application.on_exit(_shutdown_task_service)
