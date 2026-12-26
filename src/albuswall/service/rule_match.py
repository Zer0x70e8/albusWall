#
"""规则**条件**的共享原语：一个文件的"地址" + 三组 glob 匹配条件。

为什么单独一份
--------------
"这个文件命中哪条规则"这件事有两个使用者，它们必须给出**完全一样的回答**：

* 导入规则（``service/importer/rules.py``，``ingest_source.import_rules``）——
  落库前决定"这条候选改写什么 / 加哪个相簿 / 打哪些标签"；
* 去重规则（``service/dedupe/rules.py``，``ingest_source.dedupe_rules``）——
  决定"这条资产参不参与去重 / 重复与保留各打哪些标签"。

两边写的是同一套条件（``parent_dirs`` / ``names`` / ``suffixes``，组间 AND、
组内 OR）；如果各自维护一份匹配代码，同一个 JSON 会得到两种判定。所以匹配
**只有这一份实现**，两个规则模块都从这里 import。放在 ``service/rule_match.py``
（而不是两个包互 import）：服务包之间没有 import 关系（见 ``service/__init__``），
共用原语属于"共享层"，与 ``service/shared.py`` 同一性质。

这里只有**纯计算**：不读盘、不查库、不认识 DB 行。资产来源可以是
``AssetCreate`` / ``AssetDraft`` / ``Asset`` 读模型 —— 只要它有 ``file_path``
（以及可选的 ``original_name`` / ``source_id``）。

字段的口径见 :class:`AssetAddress` 的 docstring；条件组的语义见
:class:`RuleMatchSpec`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Optional, Sequence, Tuple

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免 import 依赖
    from albuswall.dto.import_ import AssetCreate

    from .importer.mutators import AssetDraft

__all__ = [
    "AssetAddress",
    "RuleMatchSpec",
    "day_directory",
    "day_taken_at",
    "matches_parent_dirs",
    "normalize_suffix",
    "suffix_chain",
]


# ===========================================================================
# 文件的"地址"：触发条件作用的那三个字段
# ===========================================================================
@dataclass(frozen=True, slots=True)
class AssetAddress:
    """一条资产的"可匹配身份"（父目录 / 逻辑名 / 尾缀）。

    全部由 ``file_path``（相对源根的 POSIX 路径）推出，**不**读
    ``original_name``：后者只是展示用名字，钩子 / 规则改过 ``file_path`` 之后
    它可能已经过时；"文件在哪、叫什么"在这条链路里以路径为唯一事实。
    不读盘、不查库 —— 匹配是纯计算。
    """

    #: 源 id（``MANUAL_SOURCE_ID`` = 0 表示手动导入的虚拟根）。
    source_id: int
    #: 相对源根的父目录（``""`` = 源根本身），POSIX 分隔符。
    parent_dir: str
    #: 完整文件名（含尾缀）。
    name: str
    #: 逻辑名：去掉**最后一段**尾缀（``a.b.png`` → ``a.b``）。
    stem: str
    #: 短尾缀（``".png"``）；没有尾缀时为空串。
    suffix: str
    #: 复合尾缀链，长 → 短：``a.tar.gz`` → ``(".tar.gz", ".gz")``。
    suffixes: Tuple[str, ...]

    @classmethod
    def from_asset(
            cls,
            asset: "AssetCreate | AssetDraft | object",
            source_id: Optional[int] = None,
    ) -> "AssetAddress":
        """从资产 DTO / 改写草稿 / 读模型构造。它们字段同名，鸭子类型即可。"""
        file_path = str(getattr(asset, "file_path", "") or "").replace("\\", "/")
        # 名字取路径的最后一段；``file_path`` 为空时才退回 ``original_name``
        # （手动导入的极端脏数据），保证"文件名"始终能算出来。
        name = PurePosixPath(file_path).name or str(
            getattr(asset, "original_name", "") or ""
        )

        directories = PurePosixPath(file_path).parent
        parent_dir = "" if str(directories) == "." else str(directories)

        # stem 去掉**最后一段**尾缀（``a.b.png`` → ``a.b``）；复合尾缀
        # （``.tar.gz``）只影响 ``suffixes`` 的匹配面，不吞掉名字里的前段。
        suffixes = suffix_chain(name)
        stem = name[: -len(suffixes[-1])] if suffixes else name
        return cls(
            source_id=int(
                getattr(asset, "source_id", 0)
                if source_id is None
                else source_id
            ),
            parent_dir=parent_dir,
            name=name,
            stem=stem,
            suffix=suffixes[-1] if suffixes else "",
            suffixes=suffixes,
        )

    @property
    def ancestors(self) -> Tuple[str, ...]:
        """自身目录 + 全部祖先目录（直到源根 ``""``），深 → 浅。"""
        parts = self.parent_dir.split("/") if self.parent_dir else []
        return tuple(
            "/".join(parts[:index]) for index in range(len(parts), -1, -1)
        )

    @property
    def rel_path(self) -> str:
        """相对源根的完整路径（父目录 + 文件名），POSIX 分隔符。

        :func:`day_taken_at` / :func:`day_directory` 要的就是这个形态：它们
        从目录段往上找日期，文件名本身不参与（源根下的文件没有目录段 →
        没有日期）。
        """
        return f"{self.parent_dir}/{self.name}" if self.parent_dir else self.name

    @property
    def parent_name(self) -> str:
        """最近一级父目录名（源根 → ``""``）。"""
        return self.parent_dir.rsplit("/", 1)[-1] if self.parent_dir else ""


def suffix_chain(name: str) -> Tuple[str, ...]:
    """``"a.tar.gz"`` → ``(".tar.gz", ".gz")``；无尾缀 → ``()``。

    尾部点（``"a."``）不算尾缀；隐藏文件（``".bashrc"``）整体是名字，
    不产生尾缀 —— 与 ``Path.suffixes`` 的口径一致，只是这里额外给出复合形式。
    """
    lowered = name.lower()
    dot = lowered.find(".", 1)  # 跳过首字符，隐藏文件不当尾缀
    if dot < 0 or dot == len(lowered) - 1:
        return ()
    pieces = lowered[dot:].split(".")[1:]      # ["tar", "gz"]
    return tuple(
        "." + ".".join(pieces[index:]) for index in range(len(pieces))
    )


def normalize_suffix(text: str) -> str:
    """``"jpg"`` / ``"*.jpg"`` / ``".JPG"`` → ``".jpg"``。"""
    value = text.strip().lower()
    if value.startswith("*"):
        value = value[1:]
    if value and not value.startswith("."):
        value = "." + value
    return value


def matches_parent_dirs(patterns: Sequence[str], address: AssetAddress) -> bool:
    """父目录条件：**任一祖先目录**命中任一模式即算命中。

    所以写 ``"walls"`` 就覆盖 ``walls/`` 及其全部子目录（``address.ancestors``
    一路到源根 ``""``）。
    """
    ancestors = address.ancestors
    return any(
        fnmatchcase(directory, pattern)
        for pattern in patterns
        for directory in ancestors
    )


# ===========================================================================
# 路径里的"日期目录"
# ===========================================================================
#: 路径里的"日级日期目录"：``2024-02-04`` / ``2024_2_4`` / ``2024.02.04``。
#: 月 / 年粒度**不**认（``2024-02`` 不猜日），见 :func:`day_directory`。
_PATH_DATE = re.compile(r"^(\d{4})[-_.](\d{1,2})[-_.](\d{1,2})$")

#: 年份的上下界：打包工具会把导入当天的 2 位数年份写成目录名（``0019-…``），
#: 那不是拍摄日。下界取 1990（数字照片之前没有这种东西），上界留足余量。
MIN_DAY_YEAR = 1990
MAX_DAY_YEAR = 2035


def day_directory(rel_path: str) -> Optional[str]:
    """相对路径里**最深**的日级日期目录 → ``"YYYY-MM-DD"``；没有则 ``None``。

    口径（**保守**，只认日级目录，不猜月 / 年）：

    * 只看目录段，**不看文件名** —— 文件名里的日期（``IMG_20240204_112233.jpg``）
      不属于这条口径；
    * 从最深的一段往上找，第一个形如 ``YYYY-MM-DD``（分隔符 ``-`` / ``_`` /
      ``.`` 都收）的目录胜出：``2024-02-04/iphone24.2.4/image.jpg`` 与
      ``2024-02-04/image.jpg`` 等价；
    * 年月日必须是**真实日期**（``2024-13-45`` 不算，继续往上找）；
    * 年份超界（< :data:`MIN_DAY_YEAR` / > :data:`MAX_DAY_YEAR`）**直接返回
      ``None``**，不回退到更浅的目录：那一层的日期是假的，它上层的日期同样
      是打包工具写的；
    * 路径没有目录段（``a.jpg``）→ ``None``。

    这是**共享原语**，两处消费：

    * 导入兜底（``service/importer/processing.py``：Exif / ffprobe 都读不到
      时间时，用目录日期填 ``taken_at``）；
    * 导入规则的 ``set_from``（``service/importer/rules.py``：规则显式要求
      "日期从目录取"时，同样用这个口径）。

    两处必须是同一份实现 —— 否则"自动兜底填的日期"和"规则填的日期"会对
    同一批文件给出不同的日。
    """
    if not rel_path:
        return None
    parts = list(PurePosixPath(rel_path.replace("\\", "/")).parts)
    if len(parts) < 2:              # 没有目录段
        return None
    for part in reversed(parts[:-1]):
        match = _PATH_DATE.match(part.strip())
        if not match:
            continue
        year = int(match.group(1))
        month = int(match.group(2))
        day = int(match.group(3))
        if not MIN_DAY_YEAR <= year <= MAX_DAY_YEAR:
            return None
        try:
            datetime(year, month, day)
        except ValueError:          # 2024-13-45 这种，继续往上找
            continue
        return f"{year:04d}-{month:02d}-{day:02d}"
    return None


def day_taken_at(rel_path: str) -> Optional[str]:
    """同 :func:`day_directory`，但返回 ``taken_at`` 的形态（``…T00:00:00``）。

    时间固定为 ``T00:00:00``：目录只给到天，编一个钟点是自欺欺人。
    """
    day = day_directory(rel_path)
    return f"{day}T00:00:00" if day else None


# ===========================================================================
# 触发条件
# ===========================================================================
@dataclass(frozen=True, slots=True)
class RuleMatchSpec:
    """编译后的 ``match``：三组模式元组（空组 = 不限制）。"""

    parent_dirs: Tuple[str, ...] = ()
    names: Tuple[str, ...] = ()
    suffixes: Tuple[str, ...] = ()

    def is_unconstrained(self) -> bool:
        return not (self.parent_dirs or self.names or self.suffixes)

    def describe(self) -> str:
        """条件的一段话：``dirs: a, b · names: x* · suffix: .png``。

        空条件（三个组都没写）= 不限制，返回 ``"*"``。多个模式用 ``, `` 连接，
        组之间用 `` · `` 分隔 —— 与 ``suffixes`` 的写法无关（尾缀统一带点、
        小写，见 :func:`normalize_suffix`）。
        """
        parts: list[str] = []
        if self.parent_dirs:
            parts.append("dirs: " + ", ".join(self.parent_dirs))
        if self.names:
            parts.append("names: " + ", ".join(self.names))
        if self.suffixes:
            parts.append("suffix: " + ", ".join(self.suffixes))
        return " · ".join(parts) if parts else "*"

    def matches(self, address: AssetAddress) -> bool:
        if self.parent_dirs and not matches_parent_dirs(
                self.parent_dirs, address):
            return False
        if self.names and not any(
                fnmatchcase(address.stem, pattern) for pattern in self.names):
            return False
        return not self.suffixes or self._matches_suffix(address)

    def _matches_suffix(self, address: AssetAddress) -> bool:
        candidates = set(address.suffixes)
        if address.suffix:
            candidates.add(address.suffix)
        return any(pattern in candidates for pattern in self.suffixes)
