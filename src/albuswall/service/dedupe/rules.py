#
"""按**源配置**（``ingest_source.dedupe_rules``）决定去重时对资产做什么。

这一层回答用户的问题：*这个源里的文件，去重时哪些要参与、重复的和要留的各
打什么标签？* 与导入规则（:mod:`albuswall.service.importer.rules`）同形：
**触发条件**（``match``，共享同一份匹配实现）+ **动作**，全部来自 JSON，
代码不认识任何具体规则。

触发条件（``match``）
---------------------
与导入规则逐字同一套（实现在 :mod:`albuswall.service.rule_match`）：
``parent_dirs``（父目录 glob，任一祖先命中）→ ``names``（逻辑名 glob，区分
大小写）→ ``suffixes``（尾缀，带不带点都行）。组间 AND、组内 OR；``match``
缺省 = 命中该源的**所有**资产。

动作（三样，都可以同时出现）
----------------------------
* ``dedupe``    —— 命中后该资产**是否参与**去重（默认 ``True``）。写
  ``false`` 就是"这个目录 / 这类文件别去重"；
* ``tags``      —— 判为重复时**每个**重复项都打的标签（默认
  ``["__system__/duplicate"]``，见 :mod:`albuswall.common.constants.dedupe`）；
* ``keep_tags`` —— 「优先保留」那一个**额外**打的标签（默认
  ``["__system__/keep"]``）。

覆盖语义：多个规则按数组顺序依次应用，命中的规则**全部**生效，**后命中的
覆盖先命中的**（三样各自整份覆盖，不做累加 —— 累加会让"这条规则不打标签"
根本写不出来）。

为什么是"以 source 为单位"
---------------------------
去重是**同源内**比较（按 ``source_id`` 分组，见
:mod:`.service` 的分组口径），所以"哪些文件参与、打什么标记"天然按源配置。
跨源比较以后再加，那时这里是"参与集合"的收口点，不用改规则形状。

「加载一次」约定
----------------
:class:`DedupeRuleSnapshot` 在 ``DedupeService.start()`` 把全部源的规则读进
内存，之后一轮去重只查内存 —— 一条资产不查一次源配置。改规则要
``DedupeService.reload_rules()``（装配层把 ``source_changed`` 接了上去）。

容错口径（与其它读路径一致）
----------------------------
脏 JSON / 坏规则项**降级**，绝不打断去重：单条规则解析失败就跳过并记
``warning``；整个快照加载失败退化为"没有规则"并记 ``warning``。写路径相反
（``IngestSourceCreate/Update`` 遇非法形态抛 ``ValueError``）。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from albuswall.common.constants.dedupe import (
    DUPLICATE_TAG_PATH,
    KEEP_TAG_PATH,
)
from albuswall.log import Logger, getLogger
from albuswall.service.rule_match import (
    AssetAddress,
    RuleMatchSpec,
    normalize_suffix,
)

__all__ = [
    "DEFAULT_KEEP_TAGS",
    "DEFAULT_TAGS",
    "DedupeRule",
    "DedupeRuleSet",
    "DedupeRuleSnapshot",
    "DedupeTarget",
]

_logger: Logger = getLogger(__name__)

#: 没写 ``tags`` / ``keep_tags`` 时的默认标签路径（系统标签根下，见
#: :mod:`albuswall.common.constants.dedupe`）。
DEFAULT_TAGS: Tuple[str, ...] = (DUPLICATE_TAG_PATH,)
DEFAULT_KEEP_TAGS: Tuple[str, ...] = (KEEP_TAG_PATH,)


# ===========================================================================
# 单条规则
# ===========================================================================
@dataclass(frozen=True, slots=True)
class DedupeRule:
    """一条编译后的去重规则（``match`` + 三样动作）。"""

    #: 规则名（``name`` 字段；缺省为空串，只用于日志）。
    name: str = ""
    #: 触发条件；未写 ``match`` 时是"恒真"。
    match: RuleMatchSpec = field(default_factory=RuleMatchSpec)
    #: 命中的资产是否参与去重；``None`` = 这条规则不改它（只有写了
    #: ``dedupe`` 键的规则才动这个开关 —— 否则一条只配 ``tags`` 的规则会把
    #: 前面规则设的 ``false`` 悄悄改回 ``true``）。
    dedupe: Optional[bool] = None
    #: 重复项要打的标签路径（``parent/child``）；``None`` = 这条规则不改它。
    tags: Optional[Tuple[str, ...]] = None
    #: 优先保留者额外要打的标签路径；``None`` = 这条规则不改它。
    keep_tags: Optional[Tuple[str, ...]] = None

    @property
    def label(self) -> str:
        """日志里用的名字：没有 ``name`` 时退回条件摘要。"""
        if self.name:
            return self.name
        return f"rule({self.match.describe()})"

    # -------------------------------------------------------------- 描述
    def describe_conditions(self) -> str:
        """这条规则"什么时候命中"（界面 / 命令行输出用）。"""
        return self.match.describe()

    def describe_actions(self) -> str:
        """这条规则"命中后做什么"；什么都没配时返回空串。

        顺序固定：先"是否参与"，再重复标签，最后保留标签 —— 与覆盖顺序一致。
        """
        parts: list[str] = []
        if self.dedupe is False:
            parts.append("skip dedupe")
        if self.tags:
            parts.append("tags " + ", ".join(self.tags))
        if self.keep_tags:
            parts.append("keep " + ", ".join(self.keep_tags))
        return " · ".join(parts)

    # ------------------------------------------------------------------ 解析
    @classmethod
    def from_json(
            cls, raw: Mapping[str, Any], index: int,
    ) -> Optional["DedupeRule"]:
        """解析一条规则；形态非法时返回 ``None``（调用方只记日志）。"""
        if not isinstance(raw, Mapping):
            _logger.warning(
                "dedupe_rules[%d] is not an object (%s); skipped",
                index, type(raw).__name__,
            )
            return None

        match = _parse_match(raw.get("match"), index)
        if match is None:
            return None                     # 已记过日志

        return cls(
            name=str(raw.get("name") or "").strip(),
            match=match,
            dedupe=_parse_bool(raw.get("dedupe"), index),
            # 缺省（键不在 / 值为空）= 这条规则不改标签；写了列表就整份覆盖。
            tags=_parse_tags(raw, "tags", index),
            keep_tags=_parse_tags(raw, "keep_tags", index),
        )


def _parse_bool(raw: Any, index: int) -> Optional[bool]:
    """``dedupe`` 开关：键不在 / 值为空 → ``None``（不改）；认不出的按 True。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    _logger.warning(
        "dedupe_rules[%d].dedupe is not a boolean (%r); treated as true",
        index, raw,
    )
    return True


def _parse_tags(
        raw: Mapping[str, Any], key: str, index: int,
) -> Optional[Tuple[str, ...]]:
    """解析 ``tags`` / ``keep_tags``；键不存在 → ``None``（不改这一项）。

    显式的空数组（``[]``）是合法意图："命中的资产一个标签都不打"，所以它和
    "没写这个键"必须区分开 —— 前者是 ``()``，后者是 ``None``。
    """
    if key not in raw or raw.get(key) is None:
        return None
    return _parse_str_list(raw.get(key), index, key)


def _parse_match(raw: Any, index: int) -> Optional[RuleMatchSpec]:
    if raw is None:
        return RuleMatchSpec()
    if not isinstance(raw, Mapping):
        _logger.warning(
            "dedupe_rules[%d].match is not an object (%s); rule skipped",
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
            "dedupe_rules[%d].%s is not a list (%s); ignored",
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


# ===========================================================================
# 规则集 + 匹配结果
# ===========================================================================
@dataclass(frozen=True, slots=True)
class DedupeTarget:
    """一条资产在去重里的**有效口径**（规则匹配完成后的结果）。"""

    #: 这条资产是否参与去重（``False`` = 完全跳过它）。
    enabled: bool = True
    #: 判为重复时给它打的标签路径（已含默认值）。
    tags: Tuple[str, ...] = DEFAULT_TAGS
    #: 它是「优先保留」者时额外打的标签路径。
    keep_tags: Tuple[str, ...] = DEFAULT_KEEP_TAGS
    #: 命中的规则名（日志 / 诊断用）。
    matched: Tuple[str, ...] = ()

    @property
    def all_tags(self) -> Tuple[str, ...]:
        """重复标签 + 保留标签，去重后保持顺序（"这条资产可能挂哪些系统标签"）。"""
        return tuple(dict.fromkeys((*self.tags, *self.keep_tags)))


@dataclass(frozen=True, slots=True)
class DedupeRuleSet:
    """一个源的规则集（已编译；``rules`` 为空的实例返回默认口径）。"""

    rules: Tuple[DedupeRule, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.rules)

    @property
    def is_empty(self) -> bool:
        return not self.rules

    # ------------------------------------------------------------------ 解析
    @classmethod
    def from_json(cls, raw: Any) -> "DedupeRuleSet":
        """从存储形态（JSON 字符串 / ``list[dict]``）编译规则集。

        坏项跳过、坏 JSON 归零，**不抛异常**（读路径容错）。
        """
        items = _coerce_rule_items(raw)
        rules: List[DedupeRule] = []
        for index, item in enumerate(items):
            rule = DedupeRule.from_json(item, index)
            if rule is not None:
                rules.append(rule)
        return cls(rules=tuple(rules))

    # ------------------------------------------------------------------ 匹配
    def resolve(self, address: AssetAddress) -> DedupeTarget:
        """按顺序应用命中规则，返回该资产的有效口径。

        没有规则 / 没有命中 → 默认口径（参与去重 + 默认标签）。
        """
        enabled = True
        tags: Tuple[str, ...] = DEFAULT_TAGS
        keep_tags: Tuple[str, ...] = DEFAULT_KEEP_TAGS
        matched: List[str] = []

        for rule in self.rules:
            if not rule.match.matches(address):
                continue
            matched.append(rule.label)
            if rule.dedupe is not None:
                enabled = rule.dedupe
            if rule.tags is not None:
                tags = rule.tags
            if rule.keep_tags is not None:
                keep_tags = rule.keep_tags

        return DedupeTarget(
            enabled=enabled, tags=tags, keep_tags=keep_tags,
            matched=tuple(matched),
        )

    def managed_tags(self) -> Tuple[str, ...]:
        """本规则集可能写到的全部标签路径（默认值 + 规则里写的，去重保序）。

        服务层靠它划"这些标签归我管"：只有管得着的标签才会被**撤掉**
        （见 :mod:`albuswall.service.dedupe.service` 的同步段落）。
        """
        paths: List[str] = [*DEFAULT_TAGS, *DEFAULT_KEEP_TAGS]
        for rule in self.rules:
            if rule.tags:
                paths.extend(rule.tags)
            if rule.keep_tags:
                paths.extend(rule.keep_tags)
        return tuple(dict.fromkeys(paths))


def _coerce_rule_items(raw: Any) -> List[Mapping[str, Any]]:
    """存储形态 → ``list[dict]``；非数组 / 坏 JSON 一律 ``[]``。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        from albuswall.utils.decode_json import json_loads_dicts

        return list(json_loads_dicts(raw))
    if not isinstance(raw, (list, tuple)):
        _logger.warning(
            "dedupe_rules is not a list (%s); treated as empty",
            type(raw).__name__,
        )
        return []
    return [item for item in raw if isinstance(item, Mapping)]


# ===========================================================================
# 启动时加载一次的快照
# ===========================================================================
class DedupeRuleSnapshot:
    """``{source_id: DedupeRuleSet}`` 的进程内快照：**只加载一次**。

    线程语义与 :class:`~albuswall.service.importer.rules.ImportRuleSnapshot`
    一致：加载受 ``_lock`` 保护且只做一次；读取是无锁的字典访问，整体替换
    而非原地修改，所以 worker 线程拿到的一定是完整的一份。
    """

    def __init__(self, loader: Callable[[], Mapping[int, Any]]) -> None:
        #: ``loader() -> {source_id: dedupe_rules 存储形态}``。
        self._loader = loader
        self._lock = threading.Lock()
        self._sets: Dict[int, DedupeRuleSet] = {}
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
        """丢弃快照并重新加载（改完源规则后调用；下次去重立即生效）。"""
        self._load()

    def _load(self) -> None:
        with self._lock:
            try:
                raw_map = self._loader() or {}
            except Exception as exc:  # noqa: BLE001 —— 规则读不到不该拦住去重
                _logger.warning(
                    "Dedupe rules unavailable (%s: %s); every source is "
                    "treated as having no rules until reload_rules()",
                    type(exc).__name__, exc,
                )
                # 失败也标记为已加载：避免每条资产都重试一次 DB 查询。
                self._sets = {}
                self._loaded = True
                return

            sets: Dict[int, DedupeRuleSet] = {}
            for source_id, raw in raw_map.items():
                rule_set = DedupeRuleSet.from_json(raw)
                if rule_set:
                    sets[int(source_id)] = rule_set
            self._sets = sets
            self._loaded = True

            if sets:
                _logger.info(
                    "Loaded dedupe rules for %d source(s): %d rule(s) total",
                    len(sets), sum(len(s.rules) for s in sets.values()),
                )

    # ------------------------------------------------------------------ 读
    def rules_for(self, source_id: int) -> DedupeRuleSet:
        """取某个源的规则集；没有规则（或未知 id）返回空集（默认口径）。"""
        if not self._loaded:
            self.preload()
        return self._sets.get(int(source_id), DedupeRuleSet())

    def managed_tags(self) -> Tuple[str, ...]:
        """全部源"归服务管"的标签路径并集（含默认值）。"""
        paths: List[str] = [*DEFAULT_TAGS, *DEFAULT_KEEP_TAGS]
        for rule_set in self._sets.values():
            paths.extend(rule_set.managed_tags())
        return tuple(dict.fromkeys(paths))

    def describe(self) -> str:
        """一行摘要（``DedupeService.describe(verbose)`` 用）。"""
        state = "loaded" if self._loaded else "not-loaded"
        rules = sum(len(s.rules) for s in self._sets.values())
        return f"{state}, sources={len(self._sets)}, rules={rules}"
