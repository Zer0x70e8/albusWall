#
"""界面层通用工具（Qt 侧）。

本包只放「视图 / presenter 都能用、又不认识业务」的东西：

* ``activation_keys`` —— 激活键过滤；
* ``media_placeholder`` —— 无图占位的外观口径（`PlaceholderStyle`）；
* ``qt_objectname_utils`` —— 按控件类型自动打 ``objectName``（主题用）；
* ``style_state`` —— 动态属性 + 重新 polish；
* ``signal_adapter`` —— **Qt 信号 ⇄ 项目自有 Signal 的统一转接器**。

其中 :class:`~albuswall.ui.utils.signal_adapter.SignalAdapter` 是 presenter
订阅 service 信号的唯一通道：service 声明并发射信号（工具在
``albuswall.utils.signals``），转接（含「后台线程 → 主线程」排队）在这里，
presenter 通过 :meth:`albuswall.ui.presenter.base.Presenter.subscribe` 使用它。
"""

from .activation_keys import (
    ACTIVATION_KEYS,
    ActivationKeyFilter,
    install_activation_key_filter,
    is_activation_key,
)
from .media_placeholder import (
    DEFAULT_PLACEHOLDER_STYLE,
    DEFAULT_TEXT_TEMPLATE,
    KIND_TOKEN,
    PlaceholderStyle,
)
from .qt_objectname_utils import auto_set_object_names
from .signal_adapter import Connection, ProcessSignal, Signal, SignalAdapter
from .style_state import (
    STATE_PROPERTY,
    repolish,
    set_widget_state,
    widget_state,
)

__all__ = [
    "ACTIVATION_KEYS",
    "DEFAULT_PLACEHOLDER_STYLE",
    "DEFAULT_TEXT_TEMPLATE",
    "KIND_TOKEN",
    "ActivationKeyFilter",
    "Connection",
    "PlaceholderStyle",
    "ProcessSignal",
    "STATE_PROPERTY",
    "Signal",
    "SignalAdapter",
    "auto_set_object_names",
    "install_activation_key_filter",
    "is_activation_key",
    "repolish",
    "set_widget_state",
    "widget_state",
]
