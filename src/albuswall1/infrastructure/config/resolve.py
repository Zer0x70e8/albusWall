#
"""候选路径解析：把「用户写的路径」收敛成唯一存在的文件。

从 ``configue/backends/__init__.py`` 的 ``resolve_candidates`` 拷来，语义
**一字不改**： ``config`` / ``config.conf`` 这类写法允许按后端后缀补全。

唯一的结构性变化是异常类型：``configue.errors`` 里的 ``ConfigFileNotFound`` /
``AmbiguousConfigFile`` 属于上层，本层（``infrastructure``）不能反向 import，
所以这里自带同义的异常（错误消息与判定规则保持一致）。
"""

from __future__ import annotations

from pathlib import Path

__all__ = [
    "ConfigResolutionError",
    "ConfigFileNotFound",
    "AmbiguousConfigFile",
    "resolve_candidates",
]


class ConfigResolutionError(Exception):
    """路径解析失败的基类。"""


class ConfigFileNotFound(ConfigResolutionError, FileNotFoundError):
    """一个候选都不存在。"""


class AmbiguousConfigFile(ConfigResolutionError):
    """多个候选同时存在（不猜，让调用方改名或写绝对路径）。"""


def resolve_candidates(base: str | Path, suffix: str) -> Path:
    """按「原路径 → ``<name><suffix>`` → ``<stem><suffix>``」挑唯一存在的文件。

    ``base`` 必须是绝对路径（调用方已 ``resolve()``/拼接好）。候选去重后
    依次判 ``exists()``：0 个 → :class:`ConfigFileNotFound`，多个 →
    :class:`AmbiguousConfigFile`（不猜，让调用方改名或写绝对路径）。

    ``base`` 已经带目标后缀时（``state.json``），额外把「再补一次后缀」的形态
    （``state.json.json``）也算作候选：这种文件名通常是手滑产物，静默选中前者
    会让改动莫名其妙地不生效，报歧义更安全。
    """
    base = Path(base)
    candidates: list[Path] = [base]
    if base.suffix.lower() != suffix:
        if base.suffix:
            candidates.append(base.with_suffix(base.suffix + suffix))
        else:
            candidates.append(base.with_suffix(suffix))
        candidates.append(base.parent / (base.stem + suffix))
    else:
        candidates.append(Path(str(base) + suffix))

    unique: list[Path] = []
    for cand in candidates:
        if cand not in unique:
            unique.append(cand)

    found = [c for c in unique if c.exists()]
    if not found:
        raise ConfigFileNotFound(
            f"config file not found: {base} (tried {[str(c) for c in unique]})"
        )
    if len(found) > 1:
        raise AmbiguousConfigFile(
            f"ambiguous file spec {base}: multiple candidates exist: "
            f"{[str(c) for c in found]}"
        )
    return found[0]
