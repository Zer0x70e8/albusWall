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

处理（四类，都可以同时出现）
----------------------------
* ``set``     —— 入库前**改写资产字段**（键是 ``AssetCreate`` 的列名；
  认不出的键在解析期就丢掉并记日志，不会拖到落库才炸）；
* ``set_from`` —— 同上，但值不是字面量而是**从文件路径取**的（键是
  ``AssetCreate`` 的列名，值见 :data:`FIELD_SOURCE_TOKENS`）。``{"taken_at":
  "parent_date"}`` 就是把目录名里的日期写进 ``taken_at``——"按文件夹日期归
  档"这类源配置走的就是它（兜底的自动填日期只在文件自己没时间时才生效，
  规则则是显式覆盖，见下）；
* ``albums``  —— 入库**后**加入相簿（按标题，不存在就建；相簿视图抽象见
  :mod:`.actions` 的 ``AlbumDirectory``）；
* ``tags``    —— 入库**后**打标签（按 ``parent/child`` 路径，不存在就建）。

多个规则按数组顺序依次应用：命中的规则**全部**生效，``set`` / ``set_from``
后者覆盖前者，``albums`` / ``tags`` 累加去重。同一条规则里同一列出在两边时
``set``（字面量）胜出 —— "派生值打底、字面量定稿"。取值取不到的列
（例如 ``parent_date`` 但路径里没有日期目录）**不写**，该列保持原值。

两条日期来路
------------
``taken_at`` 有两个来源，别混：

* **自动兜底**（``processing.process_candidate``）：Exif / ffprobe 都读不到
  时间才用目录日期填，文件自己说了算；
* **规则显式覆盖**（本模块的 ``set_from``）：规则命中就改，不管文件自己有
  没有时间 —— 前提是取得到值（没有日期目录就什么都不做，依旧是 Exif 的）。

两者共用同一份日期口径（:func:`albuswall.service.rule_match.day_taken_at`），
所以同一个文件不会出现"自动填的和规则填的不是同一天"。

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

匹配口径在共享层
----------------
``match`` 的三个条件组与"文件地址"（父目录 / 逻辑名 / 尾缀）的实现**不在本
模块**：它们在 :mod:`albuswall.service.rule_match`，去重规则（
``service/dedupe/rules.py``）用的是同一份 —— 同一个 JSON 在两处必须给出同一种
判定。本模块只做"导入语义"（``set`` / ``albums`` / ``tags`` 与规则集匹配）。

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
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from albuswall.dto.import_ import AssetCreate
from albuswall.log import Logger, getLogger
from albuswall.service.rule_match import (
    AssetAddress,
    RuleMatchSpec,
    day_taken_at,
    normalize_suffix,
)

from .mutators import AssetDraft, AssetMutationContext

__all__ = [
    "AssetAddress",
    "FIELD_SOURCE_TOKENS",
    "ImportRule",
    "ImportRuleSet",
    "ImportRuleSnapshot",
    "RuleMatchOutcome",
    "RuleMatchSpec",
    "RuleBasedMutator",
    "resolve_field_source",
]

_logger: Logger = getLogger(__name__)


#: ``set_from`` 的**值**能写什么：一块封闭的词表（键是 token，值是人话）。
#:
#: 为什么是封闭词表而不是模板语言：模板要回答"取不到怎么办 / 怎么转义 /
#: 能不能拼字符串"这一堆问题，而这里真正需要的只有"把这个字段设成路径里的
#: 某个东西"。词表可以逐项在解析期校验、在界面上原样列出（
#: ``cli/commands/source.py`` 的 ``source.rules-help`` 就是照它生成的），
#: 也永远不会有"用户写了个拼错的占位符，结果整个字符串被写进 taken_at"。
#:
#: 取值一律是字符串（或取不到 → ``None`` → 该列不写）。非字符串列的转换由
#: 落库前的 DTO 自己负责（照旧）。
FIELD_SOURCE_TOKENS: Mapping[str, str] = {
    "parent_date": (
        "最深的日期目录（YYYY-MM-DD）→ taken_at 形态 YYYY-MM-DDT00:00:00；"
        "路径里没有日期目录时不写这一列（口径见 rule_match.day_taken_at）"
    ),
    "parent_dir": '相对源根的父目录路径（源根 = ""）',
    "parent_name": '最近一级父目录名（源根 = ""）',
    "name": "文件名（含尾缀）",
    "stem": "逻辑名（去掉最后一段尾缀：a.b.png → a.b）",
    "suffix": "短尾缀，带前导点（.png）；没有尾缀时为空串",
}


def resolve_field_source(token: str, address: AssetAddress) -> Optional[str]:
    """``set_from`` 的一个 token → 这条资产上的取值；取不到返回 ``None``。

    ``None`` 的语义是"这一列别动"（不是"设成空字符串"）：``parent_date`` 在
    没有日期目录的路径上就该什么都不做 —— 文件自己的 Exif 时间还在那儿，
    把它清空是破坏而不是默认值。
    """
    if token == "parent_date":
        return day_taken_at(address.rel_path)
    if token == "parent_dir":
        return address.parent_dir
    if token == "parent_name":
        return address.parent_name
    if token == "name":
        return address.name
    if token == "stem":
        return address.stem
    if token == "suffix":
        return address.suffix
    # 词表外的 token 在解析期就被丢掉了；走到这里说明有人手搓了 ImportRule。
    _logger.warning("unknown set_from source %r; ignored", token)
    return None


#: 触发条件与"地址"的实现在共享层（导入 / 去重两套规则共用同一份匹配口径）：
#: 见 :mod:`albuswall.service.rule_match`。本模块把它们原样再导出，旧调用点
#: （``from albuswall.service.importer.rules import AssetAddress``）不必改。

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
    #: 入库前要改写的字段，但值**从路径取**：``{列名: token}``，token 见
    #: :data:`FIELD_SOURCE_TOKENS`（键与 token 都在解析期校验过）。
    field_sources: Mapping[str, str] = field(default_factory=dict)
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

        顺序固定：先 ``set_from``（派生字段），再 ``set``（字面量字段），
        再相簿，最后标签 —— 与 :class:`~.service.ImportRuleSet` 的执行顺序
        一致，读的人不用猜。``set_from`` 的值写成 ``列名=token``
        （如 ``taken_at=parent_date``），与 ``set`` 的 ``列名=值`` 形状相同，
        靠段落标签 ``set_from`` 区分。
        """
        parts: list[str] = []
        if self.field_sources:
            parts.append(
                "set_from " + ", ".join(
                    f"{name}={token}"
                    for name, token in self.field_sources.items()
                )
            )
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

    # ------------------------------------------------------------------ 取值
    def resolve_fields(self, address: AssetAddress) -> Dict[str, Any]:
        """``field_sources`` 在这条资产上的取值（取不到的列不出现在结果里）。"""
        resolved: Dict[str, Any] = {}
        for name, token in self.field_sources.items():
            value = resolve_field_source(token, address)
            if value is not None:
                resolved[name] = value
        return resolved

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
        field_sources = _parse_field_sources(raw.get("set_from"), index)
        albums = _parse_str_list(raw.get("albums"), index, "albums")
        tags = _parse_str_list(raw.get("tags"), index, "tags")

        return cls(
            name=str(raw.get("name") or "").strip(),
            match=match,
            fields=fields,
            field_sources=field_sources,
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
            normalize=normalize_suffix,
        ),
    )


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


def _parse_field_sources(raw: Any, index: int) -> Dict[str, str]:
    """解析 ``set_from``：列名必须认识，**值必须**是 :data:`FIELD_SOURCE_TOKENS` 里的 token。

    两处都比 ``set`` 严一点：

    * 列名不认识 → 丢（与 ``set`` 同一条理由：不要拖到落库才炸）；
    * token 不认识 → 丢这条**设置**（不是丢整条规则）。过去的值不是字符串
      （``{"taken_at": ["parent_date"]}``）同样丢。

    为什么 token 也校验：这里的值会**直接写进资产字段**。拼错一个 token 却
    放行，结果就是 ``taken_at`` 被写成 ``"parent_dte"`` 这种字符串 —— 比丢掉
    一条设置糟得多（那种脏数据在库里看不出来，只会让时间轴错位）。
    """
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        _logger.warning(
            "import_rules[%d].set_from is not an object (%s); ignored",
            index, type(raw).__name__,
        )
        return {}

    sources: Dict[str, str] = {}
    for key, value in raw.items():
        name = str(key)
        if name not in AssetCreate.COLUMNS:
            _logger.warning(
                "import_rules[%d].set_from has unknown asset field %r; "
                "ignored (known: %s)",
                index, name, ", ".join(AssetCreate.COLUMNS),
            )
            continue
        token = value if isinstance(value, str) else ""
        token = token.strip()
        if token not in FIELD_SOURCE_TOKENS:
            _logger.warning(
                "import_rules[%d].set_from[%r] has unknown value source %r; "
                "ignored (known: %s)",
                index, name, value, ", ".join(FIELD_SOURCE_TOKENS),
            )
            continue
        sources[name] = token
    return sources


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
        """按顺序应用命中规则，返回汇总效果。

        ``set_from`` 是**在这一步**解析成具体值的（它要 ``address``）：解析出
        来的字段与 ``set`` 的字面量落在同一个 ``fields`` 里往上层走 ——
        下游（规则改写钩子）因此还是"照字典写字段"这一件事，不需要知道某个
        值是派生的还是写死的。
        """
        matched: List[str] = []
        fields: Dict[str, Any] = {}
        albums: List[str] = []
        tags: List[str] = []

        for rule in self.rules:
            if not rule.match.matches(address):
                continue
            matched.append(rule.label)
            # 同一条规则内：派生值打底，字面量定稿（见模块文档）。
            fields.update(rule.resolve_fields(address))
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
