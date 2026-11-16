#
"""注解完整度的**窄断言**：抓什么、不抓什么，逐条写清楚。

先说结论：本文件的 AST 断言只覆盖**签名**，不覆盖**类型正确性**。它挡不住
「注解写错」，只挡住「忘了写注解」——后者在没有 mypy 的环境里是唯一能自动
守住的退化。

AST 断言覆盖的规则（本文件实现）

    R1. 每个 ``def`` 都有返回注解（含 ``-> None``）。
    R2. 每个参数都有类型注解（``self`` / ``cls`` 除外）。
    R3. ``*args`` / ``**kwargs`` 有类型注解。
    R4. 作用范围是整个 ``src/albuswall1/configue/``（不只是拆包后的 coercion，
        因为 Step 1/2/3/4 也新增了函数）。
    R5. ``type: ignore`` 只允许带错误码（``# type: ignore[xxx]``），
        禁止裸 ``# type: ignore``（裸 ignore 会连别的错误一起吞掉）。
    R6. 本包内模块的私有名（``_`` 开头）在跨模块被使用时必须存在——由
        ``test_configue1`` 的 import / 行为用例间接保证，本文件不重复。

**明确不做**（做不了或会误报，交给实现名/后续 mypy 收口）

    N1. 函数的返回值类型与 body 是否兼容（``return "x"`` 而注解是 ``int``）。
    N2. ``Optional`` 解引用、``None`` 判空、属性存在性。
    N3. 协议实现是否真的匹配（``DefaultSerializer`` 是否满足
        ``ports.Serializer``）——那要结构化子类型检查。
    N4. 泛型参数一致性（``dict[str, int]`` 里塞进 ``str``）。
    N5. 禁止裸 ``Any``：本包大量使用 ``Any``（JSON 树、动态类型声明），
        强行禁止只会诱导 ``# type: ignore`` 满天飞。``Any`` 的地方保持显式
        注解（R1/R2 已保证），但**不**做「Any 出现次数」的硬约束。

mypy --strict 在 R1–R6 之上额外覆盖（本机无 mypy、无网络，无法产出报告）

    * body 与返回注解的兼容性（N1）；
    * ``Optional`` / 属性访问 / 参数个数与类型（N2）；
    * 协议的结构化匹配（N3）——这是「描述符只按公开面调用 Resolver」这类
      约束真正的机器验证；
    * 泛型参数（N4）；
    * ``--strict`` 里的 ``warn_return_any`` / ``disallow_any_generics`` 等。

结论：**别把本文件当成 mypy 的替代品**。它保证「注解不缺」，不保证「注解对」；
在能跑 mypy 的环境里请以 mypy 为准，本文件留作 CI 无 mypy 时的下限。
"""

from __future__ import annotations

import ast
from pathlib import Path

import albuswall1.configue as configue_pkg

#: 被检查的根目录（整个 configue 包，含 coercion 子包与 utils）。
PACKAGE_DIR = Path(configue_pkg.__file__).resolve().parent


def _python_files() -> list[Path]:
    return sorted(PACKAGE_DIR.rglob("*.py"))


def test_r1_r2_r3_every_def_is_annotated() -> None:
    """R1 / R2 / R3：每个 def 都有返回注解，每个参数都有类型注解。"""
    offenders: list[str] = []

    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            where = f"{path.relative_to(PACKAGE_DIR)}:{node.lineno} {node.name}"
            if node.returns is None:
                offenders.append(f"{where} R1 (no return annotation)")
            args = (
                    list(node.args.posonlyargs)
                    + list(node.args.args)
                    + list(node.args.kwonlyargs)
            )
            for arg in args:
                if arg.arg in ("self", "cls"):
                    continue
                if arg.annotation is None:
                    offenders.append(f"{where} R2 (param {arg.arg!r})")
            if node.args.vararg and node.args.vararg.annotation is None:
                offenders.append(f"{where} R3 (*{node.args.vararg.arg})")
            if node.args.kwarg and node.args.kwarg.annotation is None:
                offenders.append(f"{where} R3 (**{node.args.kwarg.arg})")

    assert offenders == [], "\n".join(offenders)


def test_r4_the_scan_actually_reaches_every_module() -> None:
    """R4：作用域是**整个包**——防止以后有人把扫描路径悄悄缩小。"""
    relative = {p.relative_to(PACKAGE_DIR).as_posix() for p in _python_files()}

    assert "registry.py" in relative
    assert "bootstrap.py" in relative
    assert "coercion/primitives.py" in relative
    assert "coercion/containers.py" in relative
    assert "utils/annotation.py" in relative
    assert len(relative) >= 14

    # 拆包后的 coercion 必须只剩包，不再有同名单文件
    assert not (PACKAGE_DIR / "coercion.py").exists()


def test_r5_type_ignore_is_always_code_qualified() -> None:
    """R5：不许裸 ``# type: ignore``（会连别的错误一起吞掉）。"""
    offenders: list[str] = []
    for path in _python_files():
        for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1,
        ):
            if "# type: ignore" not in line:
                continue
            tail = line.split("# type: ignore", 1)[1].strip()
            if not tail.startswith("["):
                offenders.append(
                    f"{path.relative_to(PACKAGE_DIR)}:{lineno}: {line.strip()}"
                )
    assert offenders == [], "\n".join(offenders)
