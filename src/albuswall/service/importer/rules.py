#
"""按**源配置**（``ingest_source.import_rules``）在入库前处理资产。

这一层回答用户的问题：*这个源扫进来的文件，除了"存成一行资产"，还要做点什么？*
三个触发条件、三类处理，全部来自 JSON，代码不认识任何具体规则：

触发条件（``match``，缺省 = 命中该源的所有资产）
------------------------------------------------
* ``parent_dirs`` —— 文件所在的**父目录**（相对源根，``""`` 表示源根本身），
  以 glob 匹配**任一祖先目录**：写 ``"walls"`` 就覆盖 ``walls/`` 及其全部子目录。
  这是"可能的父目录"：一个文件可能同时落进多个规则的目录条件；
* ``names``       —— 文件**逻辑名**（去掉尾缀的 stem，如 ``a.b.png`` → ``a.b``），
  glob 匹配，区分大小写；
* ``suffixes``    —— **尾缀**，带不带点都行，大小写不敏感；多段尾缀（``.tar.gz``）
  会同时以 ``".tar.gz"`` 与 ``".gz"`` 参与匹配，写哪个都行。

条件组之间是 **AND**，组内任一模式命中即算命中（**OR**）；``match`` 缺省或
三个组都为空 = 恒真。

处理（三类，都可以同时出现）
----------------------------
* ``set``     —— 入库前**改写资产字段**（键是 ``AssetCreate`` 的列名；
  认不出的键在解析期就丢掉并记日志，不会拖到落库才炸）；
* ``albums``  —— 入库**后**加入相簿（按标题，不存在就建；相簿视图抽象见
  :mod:`.actions` 的 ``AlbumDirectory``）；
* ``tags``    —— 入库**后**打标签（按 ``parent/child`` 路径，不存在就建）。

多个规则按数组顺序依次应用：命中的规则**全部**生效，``set`` 后者覆盖前者，
``albums`` / ``tags`` 累加去重。

两个"一次"约定
--------------
* **解析一次**：:class:`ImportRuleSet` 在加载时把 JSON 编译成模式元组，
  之后每条资产只做匹配，不再碰 JSON；
* **加载一次**：:class:`ImportRuleSnapshot` 在**启动时**（``ImportService.start``）
  把全部源的规则读进内存，之后整轮导入只查内存 —— 导入一条资产不查一次
  源配置。改规则要 ``ImportService.reload_import_rules()``（或重启）。

给界面的"一行话"
----------------
:meth:`ImportRule.describe_conditions` / :meth:`ImportRule.describe_actions`
把一条规则压成两段人话（条件 / 处理）。**它按解析后的语义生成**，不是把
JSON 原样贴出来 —— 所以 ``"suffixes": ["PNG"]`` 会显示成 ``.png``，
认不出的 ``set`` 键根本不会出现。源详情页的规则列表就是照这两段画的
（``ui/model/import_rules.py``），CLI 的 ``source.rules`` 也复用它们：一份
形状解释，两个出口。

容错口径（与其它读路径一致）
----------------------------
脏 JSON / 坏规则项**降级**，绝不打断导入：单条规则解析失败就跳过它并记
``warning``；整个快照加载失败则退化为"没有规则"并记 ``error``。写路径相反
（``IngestSourceCreate/Update`` 遇非法形态抛 ``ValueError``，见
``dto/source/command.py``）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from albuswall.dto.import_ import AssetCreate
from albuswall.log import Logger, getLogger

from .mutators import AssetDraft, AssetMutationContext

__all__ = [
    "AssetAddress",
    "ImportRule",
    "ImportRuleSet",
    "ImportRuleSnapshot",
    "RuleMatchOutcome",
    "RuleMatchSpec",
    "RuleBasedMutator",
]

_logger: Logger = getLogger(__name__)


# ===========================================================================
# 文件的"地址"：触发条件作用的那三个字段
# ===========================================================================
@dataclass(frozen=True, slots=True)
class AssetAddress:
    """一条资产在源里的可匹配身份（父目录 / 逻辑名 / 尾缀）。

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
            asset: "AssetCreate | AssetDraft",
            source_id: Optional[int] = None,
    ) -> "AssetAddress":
        """从资产 DTO（或改写草稿）构造。两个对象字段同名，鸭子类型即可。"""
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
        suffixes = _suffix_chain(name)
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


def _suffix_chain(name: str) -> Tuple[str, ...]:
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
        小写，见 :func:`_normalize_suffix`）。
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
        if self.parent_dirs and not _matches_parent_dirs(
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


def _matches_parent_dirs(patterns: Sequence[str], address: AssetAddress) -> bool:
    ancestors = address.ancestors
    return any(
        fnmatchcase(directory, pattern)
        for pattern in patterns
        for directory in ancestors
    )


# ===========================================================================
# 单条规则
# ===========================================================================
@dataclass(frozen=True, slots=True)
class ImportRule:
    """一条编译后的导入规则（``match`` + 三类处理）。"""

    #: 规则名（``name`` 字段；缺省为空串，只用于日志）。
    name: str = ""
    #: 触发条件；未写 ``match`` 时是"恒真"。
    match: RuleMatchSpec = field(default_factory=RuleMatchSpec)
    #: 入库前要改写的资产字段（键已校验过是 ``AssetCreate`` 的列名）。
    fields: Mapping[str, Any] = field(default_factory=dict)
    #: 入库后加入的相簿标题。
    albums: Tuple[str, ...] = ()
    #: 入库后打的标签路径（``parent/child``）。
    tags: Tuple[str, ...] = ()

    @property
    def label(self) -> str:
        """日志里用的名字：没有 ``name`` 时退回条件摘要。"""
        if self.name:
            return self.name
        parts = []
        if self.match.parent_dirs:
            parts.append(f"dirs={list(self.match.parent_dirs)}")
        if self.match.names:
            parts.append(f"names={list(self.match.names)}")
        if self.match.suffixes:
            parts.append(f"suffixes={list(self.match.suffixes)}")
        return "rule(" + ", ".join(parts) + ")" if parts else "rule(*)"

    # -------------------------------------------------------------- 描述
    def describe_conditions(self) -> str:
        """这条规则"什么时候命中"（界面列表左半格 / 命令行输出用）。"""
        return self.match.describe()

    def describe_actions(self) -> str:
        """这条规则"命中后做什么"（界面列表右半格）；什么都没配时返回空串。

        顺序固定：先字段改写（``set``），再相簿，最后标签 —— 与
        :class:`~.service.ImportRuleSet` 的执行顺序一致，读的人不用猜。
        """
        parts: list[str] = []
        if self.fields:
            parts.append(
                "set " + ", ".join(
                    f"{name}={_short(value)}"
                    for name, value in self.fields.items()
                )
            )
        if self.albums:
            parts.append("album " + ", ".join(self.albums))
        if self.tags:
            parts.append("tags " + ", ".join(self.tags))
        return " · ".join(parts)

    # ------------------------------------------------------------------ 解析
    @classmethod
    def from_json(cls, raw: Mapping[str, Any], index: int) -> Optional["ImportRule"]:
        """解析一条规则；形态非法时返回 ``None``（调用方只记日志）。"""
        if not isinstance(raw, Mapping):
            _logger.warning(
                "import_rules[%d] is not an object (%s); skipped",
                index, type(raw).__name__,
            )
            return None

        match = _parse_match(raw.get("match"), index)
        if match is None:
            return None                     # 已记过日志

        fields = _parse_fields(raw.get("set"), index)
        albums = _parse_str_list(raw.get("albums"), index, "albums")
        tags = _parse_str_list(raw.get("tags"), index, "tags")

        return cls(
            name=str(raw.get("name") or "").strip(),
            match=match,
            fields=fields,
            albums=albums,
            tags=tags,
        )


def _short(value: Any, *, limit: int = 24) -> str:
    """把 ``set`` 里的值压成一行短文本（``None`` → ``null``，列表 → ``[..]``）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value).replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _parse_match(raw: Any, index: int) -> Optional[RuleMatchSpec]:
    if raw is None:
        return RuleMatchSpec()
    if not isinstance(raw, Mapping):
        _logger.warning(
            "import_rules[%d].match is not an object (%s); rule skipped",
            index, type(raw).__name__,
        )
        return None

    return RuleMatchSpec(
        parent_dirs=_parse_str_list(
            raw.get("parent_dirs"), index, "match.parent_dirs",
            normalize=lambda text: text.replace("\\", "/").strip("/"),
        ),
        names=_parse_str_list(raw.get("names"), index, "match.names"),
        suffixes=_parse_str_list(
            raw.get("suffixes"), index, "match.suffixes",
            normalize=_normalize_suffix,
        ),
    )


def _normalize_suffix(text: str) -> str:
    """``"jpg"`` / ``"*.jpg"`` / ``".JPG"`` → ``".jpg"``。"""
    value = text.strip().lower()
    if value.startswith("*"):
        value = value[1:]
    if value and not value.startswith("."):
        value = "." + value
    return value


def _parse_str_list(
        raw: Any,
        index: int,
        what: str,
        normalize: Callable[[str], str] | None = None,
) -> Tuple[str, ...]:
    """把 JSON 里的字符串 / 字符串数组归一成去重后的元组（保留顺序）。"""
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        _logger.warning(
            "import_rules[%d].%s is not a list (%s); ignored",
            index, what, type(raw).__name__,
        )
        return ()

    values: List[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not text:
            continue
        values.append(normalize(text) if normalize is not None else text)
    return tuple(dict.fromkeys(values))


def _parse_fields(raw: Any, index: int) -> Dict[str, Any]:
    """解析 ``set``：只保留 ``AssetCreate`` 认识的列名，其它键记日志后丢弃。"""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        _logger.warning(
            "import_rules[%d].set is not an object (%s); ignored",
            index, type(raw).__name__,
        )
        return {}

    fields: Dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key)
        if name not in AssetCreate.COLUMNS:
            _logger.warning(
                "import_rules[%d].set has unknown asset field %r; ignored "
                "(known: %s)", index, name, ", ".join(AssetCreate.COLUMNS),
            )
            continue
        fields[name] = value
    return fields


# ===========================================================================
# 规则集：一次匹配，汇总全部命中规则的效果
# ===========================================================================
@dataclass(frozen=True, slots=True)
class RuleMatchOutcome:
    """一个文件命中的全部规则汇总后的效果。"""

    #: 命中的规则名（日志用）。
    matched: Tuple[str, ...] = ()
    #: 入库前要改写的字段（后命中的规则覆盖先命中的）。
    fields: Mapping[str, Any] = field(default_factory=dict)
    #: 入库后加入的相簿标题（按出现顺序去重）。
    albums: Tuple[str, ...] = ()
    #: 入库后要打的标签路径（按出现顺序去重）。
    tags: Tuple[str, ...] = ()

    def is_empty(self) -> bool:
        return not (self.fields or self.albums or self.tags)


@dataclass(frozen=True, slots=True)
class ImportRuleSet:
    """一个源的规则集（已编译；``rules`` 为空的实例是恒等的空操作）。"""

    rules: Tuple[ImportRule, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rules)

    @property
    def is_empty(self) -> bool:
        return not self.rules

    # ------------------------------------------------------------------ 解析
    @classmethod
    def from_json(cls, raw: Any) -> "ImportRuleSet":
        """从存储形态（JSON 字符串 / ``list[dict]``）编译规则集。

        坏项跳过、坏 JSON 归零，**不抛异常**（读路径容错）。
        """
        items = _coerce_rule_items(raw)
        rules: List[ImportRule] = []
        for index, item in enumerate(items):
            rule = ImportRule.from_json(item, index)
            if rule is not None:
                rules.append(rule)
        return cls(rules=tuple(rules))

    # ------------------------------------------------------------------ 匹配
    def match(self, address: AssetAddress) -> RuleMatchOutcome:
        """按顺序应用命中规则，返回汇总效果。"""
        matched: List[str] = []
        fields: Dict[str, Any] = {}
        albums: List[str] = []
        tags: List[str] = []

        for rule in self.rules:
            if not rule.match.matches(address):
                continue
            matched.append(rule.label)
            fields.update(rule.fields)
            albums.extend(rule.albums)
            tags.extend(rule.tags)

        return RuleMatchOutcome(
            matched=tuple(matched),
            fields=fields,
            albums=tuple(dict.fromkeys(albums)),
            tags=tuple(dict.fromkeys(tags)),
        )


def _coerce_rule_items(raw: Any) -> List[Mapping[str, Any]]:
    """存储形态 → ``list[dict]``；非数组 / 坏 JSON 一律 ``[]``。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        from albuswall.utils.decode_json import json_loads_dicts

        return list(json_loads_dicts(raw))
    if not isinstance(raw, (list, tuple)):
        _logger.warning(
            "import_rules is not a list (%s); treated as empty",
            type(raw).__name__,
        )
        return []
    return [item for item in raw if isinstance(item, Mapping)]


# ===========================================================================
# 启动时加载一次的快照
# ===========================================================================
class ImportRuleSnapshot:
    """``{source_id: ImportRuleSet}`` 的进程内快照：**只加载一次**。

    为什么不让导入 worker 每轮（或每条资产）查一次源配置：规则是**配置**，
    不是数据；一轮导入几万条资产，查一次就够。``ImportService.start()``
    调 :meth:`preload`，之后 :meth:`rules_for` 只读内存。

    线程语义
    --------
    * 加载受 ``_lock`` 保护，且只做一次（``_loaded`` 后不再进 DB）；
    * 读取是无锁的字典访问 —— 快照对象整体替换（``reload`` 时），
      不做原地修改，所以 worker 线程拿到的一定是完整的一份。
    """

    def __init__(self, loader: Callable[[], Mapping[int, Any]]) -> None:
        #: ``loader() -> {source_id: import_rules 存储形态}``。
        self._loader = loader
        self._lock = threading.Lock()
        self._sets: Dict[int, ImportRuleSet] = {}
        self._loaded = False

    # ------------------------------------------------------------------ 加载
    @property
    def loaded(self) -> bool:
        """是否已经加载过（``preload`` / 首次 ``rules_for`` / ``reload``）。"""
        return self._loaded

    def preload(self) -> None:
        """启动时加载一次（幂等：已加载则什么都不做）。"""
        if self._loaded:
            return
        self._load()

    def reload(self) -> None:
        """丢弃快照并重新加载（改完源规则后调用；下次匹配立即生效）。"""
        self._load()

    def _load(self) -> None:
        with self._lock:
            try:
                raw_map = self._loader() or {}
            except Exception as exc:  # noqa: BLE001 —— 规则读不到不该拦住导入
                # **一行** warning，不打 traceback：这条路径失败几乎总是"库打不开
                # / schema 版本不对"，真正的原因在别处已经报过（那条才是要看的）。
                # 早期版本在这里 ``logger.exception``：一个坏库会刷出几十份完整
                # traceback，把启动期真正的那条 CRITICAL 埋掉。
                _logger.warning(
                    "Import rules unavailable (%s: %s); every source is "
                    "treated as having no rules until reload_import_rules()",
                    type(exc).__name__, exc,
                )
                # 失败也标记为已加载：避免每条候选都重试一次 DB 查询。
                self._sets = {}
                self._loaded = True
                return

            sets: Dict[int, ImportRuleSet] = {}
            for source_id, raw in raw_map.items():
                rule_set = ImportRuleSet.from_json(raw)
                if rule_set:
                    sets[int(source_id)] = rule_set
            self._sets = sets
            self._loaded = True

            if sets:
                _logger.info(
                    "Loaded import rules for %d source(s): %d rule(s) total",
                    len(sets), sum(len(s.rules) for s in sets.values()),
                )

    # ------------------------------------------------------------------ 读
    def rules_for(self, source_id: int) -> ImportRuleSet:
        """取某个源的规则集；没有规则（或未知 id）返回空集（恒等）。"""
        if not self._loaded:
            self.preload()
        return self._sets.get(int(source_id), ImportRuleSet())

    def describe(self) -> str:
        """一行摘要（``ImportService`` 的 ``describe(verbose)`` 用）。"""
        state = "loaded" if self._loaded else "not-loaded"
        rules = sum(len(s.rules) for s in self._sets.values())
        return f"{state}, sources={len(self._sets)}, rules={rules}"


# ===========================================================================
# 把规则接成改写链上的一个 mutator
# ===========================================================================
class RuleBasedMutator:
    """把源规则接成落库前的改写钩子（``AssetMutator`` 的一个实现）。

    做两件事，都来自配置而不是代码：

    1. 命中的规则里有 ``set`` → 直接改草稿（任意 ``AssetCreate`` 字段）；
    2. 命中的规则里有 ``albums`` / ``tags`` → 排进
       :class:`~.mutators.AssetPlan`，由服务层入库后执行。

    在改写链里的位置：``ImportService`` 把它放在链首，宿主注册的钩子排在
    它后面 —— 这样"源级配置"先给出基线，插件 / 宿主可以覆盖它。
    """

    def __init__(self, rules: ImportRuleSnapshot) -> None:
        self._rules = rules

    def __repr__(self) -> str:
        return f"RuleBasedMutator(rules={self._rules.describe()})"

    def __call__(
            self, draft: AssetDraft, context: AssetMutationContext,
    ) -> None:
        rule_set = self._rules.rules_for(context.candidate.source_id)
        if not rule_set:
            return

        address = AssetAddress.from_asset(
            draft, source_id=context.candidate.source_id,
        )
        outcome = rule_set.match(address)
        if outcome.is_empty():
            return

        # 字段名在解析期已经校验过（都是 AssetCreate.COLUMNS），这里直接写。
        for name, value in outcome.fields.items():
            setattr(draft, name, value)

        context.plan.add_album(*outcome.albums)
        context.plan.add_tags(*outcome.tags)

        _logger.debug(
            "Import rules matched candidate %s (%s): fields=%s albums=%s "
            "tags=%s rules=%s",
            context.candidate.uuid, address.parent_dir or ".",
            sorted(outcome.fields), list(outcome.albums), list(outcome.tags),
            list(outcome.matched),
        )
