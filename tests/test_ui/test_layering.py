# test_layering: 视图层不许 import 它的下游（presenter 等使用方）。

"""界面层的「下游」= 用它的那一侧：presenter / 插件 / 命令层 / service。

``albuswall.ui`` 里只有两处允许认识 presenter：

* ``albuswall/ui/__init__.py`` —— 包的**门面**，对外 ``from albuswall.ui import
  MainPresenter`` 就靠它转出；
* ``albuswall/ui/bootstrap.py`` —— **装配层**，负责把窗口和 presenter 接起来。

其余模块是视图（``ui.window`` / ``ui.widgets`` / ``ui.model`` / ``ui.delegate``
/ ``ui.anims`` / ``ui.setting`` / ``ui.keymap`` / ``ui.utils`` / ``ui.platform``
以及 ``ui/i18n.py`` …）和被动的主循环 :mod:`albuswall.ui.application`，
它们只发意图信号、只暴露 ``set_model`` 这类直接接口。视图一旦 import 了
presenter，依赖方向就反了：想单独预览一个页面就得先拉起整棵 presenter 树，
「换内容 = 换页面控件」这条约定也随之作废。

本模块把这条线钉成三条断言：

1. 视图模块**不得** import 下游前缀（:data:`FORBIDDEN`）；
2. 视图模块**只能** import 上游（stdlib / PySide6 / common / configue / core /
   resources / utils / 界面层自身），例外逐个列在
   :data:`ALLOWED_PROJECT_EXCEPTIONS`；
3. 整个 ``albuswall/ui`` 里 import presenter 的模块**恰好**是门面与装配层
   —— 证明第 1、2 条不是「没扫到」而是真的成立。

扫描是纯 AST 的：不 import 被检查的模块，因此不受 Qt / 配置声明的影响。
注意 ``if TYPE_CHECKING:`` 里的 import 同样计入 —— 类型注解也是耦合，视图层
连「只在类型里认识 presenter」都不需要。
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 仓库根 / 源码根 / 界面包根。
REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
UI_ROOT = SRC_ROOT / "albuswall" / "ui"

#: 视图层的子包（整棵扫描）。
VIEW_SUBPACKAGES: tuple[str, ...] = (
    "anims",
    "delegate",
    "keymap",
    "model",
    "platform",
    "setting",
    "utils",
    "widgets",
    "window",
)

#: 视图层的单文件模块（与子包同等对待）。
VIEW_MODULES: tuple[str, ...] = (
    "application.py",
    "i18n.py",
    "languages.py",
)

#: 允许 import presenter 的两个模块（门面 + 装配层）。
FACADE_MODULE = "albuswall.ui"
ASSEMBLY_MODULE = "albuswall.ui.bootstrap"

#: 视图模块 imports 到这些前缀就算越界（下游 = 用它的人）。
FORBIDDEN: tuple[str, ...] = (
    "albuswall.ui.presenter",
    "albuswall.plugins",
    "albuswall.cli",
    "albuswall.service",
    "albuswall.repositories",
)

#: 视图层可以依赖的项目内上游（``albuswall`` 本身是 ``from albuswall import
#: resources`` 这条导入的落地形式，只允许取 resources / common 这类包）。
ALLOWED_PROJECT_PREFIXES: tuple[str, ...] = (
    "albuswall.common",
    "albuswall.configue",
    "albuswall.core",
    "albuswall.log",
    "albuswall.resources",
    "albuswall.utils",
    "albuswall.ui",
)

#: 上游里允许「只取一个子模块」的精确例外（逐个列出来，不为整棵开洞）。
ALLOWED_PROJECT_EXCEPTIONS: tuple[str, ...] = (
    # image_loader 用它的 LRU 做解码缓存；纯数据结构，不含业务。
    "albuswall.infrastructure.lru_cache",
    # keymap.config 只取 APP（应用标识常量）用，不碰平台层的行为。
    "albuswall.infrastructure.platform",
)

#: 允许的第三方根（界面层只认 Qt）。
ALLOWED_THIRD_PARTY: tuple[str, ...] = ("PySide6",)


# ---------------------------------------------------------------------------
# 收集要扫描的文件
# ---------------------------------------------------------------------------
def _is_source(path: Path) -> bool:
    return path.is_file() and "__pycache__" not in path.parts


def _view_modules() -> list[Path]:
    """视图层的全部 ``.py``（按路径排序，报错信息稳定）。"""
    modules: list[Path] = [UI_ROOT / name for name in VIEW_MODULES]
    for subpackage in VIEW_SUBPACKAGES:
        modules.extend((UI_ROOT / subpackage).rglob("*.py"))
    return sorted(path for path in modules if _is_source(path))


def _module_name(path: Path) -> str:
    """文件路径 → 点分模块名（``__init__.py`` 归到包名）。"""
    parts = list(path.relative_to(SRC_ROOT).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


# ---------------------------------------------------------------------------
# AST：把 import 解析成绝对模块名
# ---------------------------------------------------------------------------
def _package_of(path: Path) -> str:
    """文件所在包的模块名（相对 import 的解析起点）。"""
    name = _module_name(path)
    return name if path.name == "__init__.py" else name.rsplit(".", 1)[0]


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    """``from ..x import y`` → ``albuswall.ui.x``。"""
    parts = package.split(".") if package else []
    up = max(0, level - 1)
    if up:
        parts = parts[:-up] if up <= len(parts) else []
    tail = [module] if module else []
    return ".".join([*parts, *tail])


def iter_imports(path: Path) -> Iterator[str]:
    """文件里所有 import 的绝对模块名（含 ``TYPE_CHECKING`` 块里的）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = _package_of(path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = _resolve_relative(package, node.level, node.module)
            if base:
                yield base
            for alias in node.names:
                if alias.name == "*":
                    continue
                yield f"{base}.{alias.name}" if base else alias.name


def _is_upstream(name: str) -> bool:
    """``name`` 是否属于视图层可以依赖的上游。"""
    root = name.split(".", 1)[0]
    if root in sys.stdlib_module_names:
        return True
    if root in ALLOWED_THIRD_PARTY:
        return True
    if name == "albuswall":                     # from albuswall import resources
        return True
    if _is_allowed_exception(name):
        return True
    return any(
        name == prefix or name.startswith(f"{prefix}.")
        for prefix in ALLOWED_PROJECT_PREFIXES
    )


def _is_allowed_exception(name: str) -> bool:
    return any(
        name == exception or name.startswith(f"{exception}.")
        for exception in ALLOWED_PROJECT_EXCEPTIONS
    )


def _is_forbidden(name: str) -> bool:
    """下游前缀命中且不在「精确例外」里，才算越界。"""
    if _is_allowed_exception(name):
        return False
    return name.startswith(FORBIDDEN)


def _offenders(path: Path, predicate) -> list[str]:
    return sorted({name for name in iter_imports(path) if predicate(name)})


# ---------------------------------------------------------------------------
# 1) 视图模块不许 import 下游
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", _view_modules(), ids=_module_name)
def test_view_module_does_not_import_its_consumers(path: Path) -> None:
    """视图只发信号，不认识 presenter / 插件 / 命令层 / service / 仓储。"""
    offenders = _offenders(path, _is_forbidden)
    assert not offenders, (
        f"{_module_name(path)} import 了下游 {offenders}：\n"
        "视图层必须对 presenter 一无所知。要做的事请改成「发意图信号」或\n"
        "「暴露 set_xxx 直接接口」，由 presenter 那边接线。"
    )


# ---------------------------------------------------------------------------
# 2) 视图模块只 import 上游
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("path", _view_modules(), ids=_module_name)
def test_view_module_imports_upstream_only(path: Path) -> None:
    """连「没被点名」的新依赖也不许悄悄加进来。"""
    offenders = _offenders(path, lambda n: not _is_upstream(n))
    assert not offenders, (
        f"{_module_name(path)} import 了上游白名单之外的模块 {offenders}。\n"
        "如果这确实是界面层的上游，请把前缀加进 ALLOWED_PROJECT_PREFIXES\n"
        "（或作为精确例外加进 ALLOWED_PROJECT_EXCEPTIONS），并写清理由。"
    )


# ---------------------------------------------------------------------------
# 3) 全包口径：只有门面与装配层认识 presenter
# ---------------------------------------------------------------------------
def _ui_modules() -> list[Path]:
    return sorted(path for path in UI_ROOT.rglob("*.py") if _is_source(path))


def test_only_the_facade_and_assembly_layer_import_the_presenter() -> None:
    """``albuswall.ui`` 里 import presenter 的模块恰好是门面 + 装配层。"""
    importers = set()
    for path in _ui_modules():
        name = _module_name(path)
        if name == "albuswall.ui.presenter" or name.startswith(
                "albuswall.ui.presenter."):
            continue                            # presenter 包内部互相 import 正常
        if any(n.startswith("albuswall.ui.presenter") for n in iter_imports(path)):
            importers.add(name)
    assert importers == {FACADE_MODULE, ASSEMBLY_MODULE}, (
        "只有包门面与装配层可以 import presenter，实际是："
        f"{sorted(importers)}"
    )


def test_scan_actually_covers_the_view_layer() -> None:
    """防止「扫描为空所以永远通过」：视图层确实有一堆模块被扫到。"""
    modules = _view_modules()
    assert len(modules) > 40, f"只扫到 {len(modules)} 个视图模块，扫描规则可能失效"
    names = {_module_name(path) for path in modules}
    assert "albuswall.ui.window.detail" in names
    assert "albuswall.ui.window.detail_status_bar" in names
    # 门面 / 装配层 / presenter 包本身不在视图集合里
    assert FACADE_MODULE not in names
    assert ASSEMBLY_MODULE not in names
    assert not any(name.startswith("albuswall.ui.presenter") for name in names)
