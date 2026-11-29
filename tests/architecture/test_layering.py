#
"""分层约束：新配置管道的 import 方向。

这套断言故意**只扫指定范围**，而不是「全仓库都不许反向依赖」——``configue``
的旧 codec（``backends/ini.py``、``backends/json.py``）里本来就有「延迟
import ``albuswall.infrastructure.fs``」的写法，全局扫描会立刻失败，而那些
文件本阶段一个字符都不能改。

规则（对应需求 4.1）：

* ``infrastructure/config/**`` 不许 import ``configue/**``（只扫新目录，
  豁免 ``infrastructure/`` 其它旧文件）；
* ``configue/ports.py`` / ``configue/serializer.py`` 不许 import
  ``infrastructure/**``（只扫这两个新文件）；
* ``textstore.py`` 不许 import ``ini.py`` / ``json_.py``；
* ``ini.py`` 与 ``json_.py`` 互不 import；
* ``fs.py``（底层原语）不许 import ``configue/**`` 与
  ``infrastructure/config/**``。

``if TYPE_CHECKING:`` 块里的 import 不算运行时依赖：它们只给注解用，不会
在 import 期把对方的模块拖起来（``infrastructure/config/__init__.py`` 就靠
这一条写 ``registry: BackendRegistry | None`` 而不违反方向约束）。
"""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src" / "albuswall"

INFRA_CONFIG = SRC / "infrastructure" / "config"


# ---------------------------------------------------------------------------
# AST 工具
# ---------------------------------------------------------------------------

def _is_type_checking(test: ast.expr) -> bool:
    """``if TYPE_CHECKING:`` / ``if typing.TYPE_CHECKING:``"""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _package_of(path: Path) -> str:
    """``.../infrastructure/config/ini.py`` → ``albuswall.infrastructure.config``。"""
    rel = path.resolve().relative_to(SRC)
    parts = ["albuswall", *rel.parts[:-1]]
    return ".".join(parts)


def _resolve_relative(path: Path, module: str | None, level: int) -> str:
    if not level:
        return module or ""  # 绝对 import：原样
    package = _package_of(path).split(".")
    # level=1 是当前包，level=2 是上一级
    package = package[: len(package) - (level - 1)]
    if module:
        package = [*package, module]
    return ".".join(package)


def _iter_imports(path: Path, *, include_type_checking: bool = False):
    """产出这个文件 import 到的**绝对模块名**（不展开 ``from x import y`` 的 y）。"""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    found: list[str] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.If) and not include_type_checking \
                    and _is_type_checking(child.test):
                continue
            if isinstance(child, ast.Import):
                found.extend(alias.name for alias in child.names)
            elif isinstance(child, ast.ImportFrom):
                found.append(_resolve_relative(path, child.module, child.level or 0))
            else:
                walk(child)

    walk(tree)
    return found


def _modules_to_scan(path: Path, *, include_type_checking: bool = False) -> set[str]:
    modules = _iter_imports(path, include_type_checking=include_type_checking)
    return {name for name in modules if name}


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


# ---------------------------------------------------------------------------
# 断言
# ---------------------------------------------------------------------------

def test_infrastructure_config_does_not_import_configue():
    files = sorted(p for p in INFRA_CONFIG.rglob("*.py") if "__pycache__" not in p.parts)
    assert files, "infrastructure/config 目录不存在或为空"

    offenders: list[str] = []
    for path in files:
        for module in _modules_to_scan(path):
            if _matches(module, "albuswall.configue"):
                offenders.append(f"{path.relative_to(REPO_ROOT)} → {module}")
    assert not offenders, "基础设施层反向依赖了配置层:\n" + "\n".join(offenders)


def test_new_configue_files_do_not_import_infrastructure():
    for name in ("ports.py", "serializer.py"):
        path = SRC / "configue" / name
        assert path.is_file(), f"缺少 {name}"
        offenders = [
            module
            for module in _modules_to_scan(path)
            if _matches(module, "albuswall.infrastructure")
        ]
        assert not offenders, f"configue/{name} 依赖了 infrastructure: {offenders}"


def test_textstore_does_not_import_codecs():
    path = INFRA_CONFIG / "textstore.py"
    offenders = [
        module
        for module in _modules_to_scan(path)
        if _matches(module, "albuswall.infrastructure.config.ini")
        or _matches(module, "albuswall.infrastructure.config.json_")
    ]
    assert not offenders, f"textstore 依赖了 codec: {offenders}"


def test_ini_and_json_codecs_are_independent():
    ini = _modules_to_scan(INFRA_CONFIG / "ini.py")
    js = _modules_to_scan(INFRA_CONFIG / "json_.py")

    assert not [m for m in ini if _matches(m, "albuswall.infrastructure.config.json_")]
    assert not [m for m in js if _matches(m, "albuswall.infrastructure.config.ini")]


def test_fs_primitive_does_not_import_config_layers():
    path = SRC / "infrastructure" / "fs.py"
    offenders = [
        module
        for module in _modules_to_scan(path)
        if _matches(module, "albuswall.configue")
        or _matches(module, "albuswall.infrastructure.config")
    ]
    assert not offenders, f"fs.py 依赖了配置层: {offenders}"


def test_type_checking_imports_are_not_runtime_dependencies():
    """``if TYPE_CHECKING:`` 里的 import 只算注解，不算运行时依赖。"""
    path = INFRA_CONFIG / "__init__.py"
    runtime = _modules_to_scan(path)
    full = _modules_to_scan(path, include_type_checking=True)

    assert any(_matches(m, "albuswall.configue") for m in full)
    assert not any(_matches(m, "albuswall.configue") for m in runtime)
