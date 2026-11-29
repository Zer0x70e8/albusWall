#
""""""

from albuswall.core import Container

from .config import register_config_backends
from .database import register_database
from .task import register_task_service
from .trigger import register_trigger_service
from .reconcile import register_reconciler
from .ipc import register_ipc

_REG_MAP = {
    "database": register_database,
    "task": register_task_service,
    "trigger": register_trigger_service,
    "reconcile": register_reconciler,
    "ipc": register_ipc,
}


def registry_infrastructure(container: Container):
    # 新配置管道的内置 codec（INI / JSON）。幂等、不依赖 container：它注册的是
    # 「格式 → 文本」的纯转换器，没有生命周期，所以先于各个服务注册。
    register_config_backends()
    for factory in _REG_MAP.values():
        factory(container)
