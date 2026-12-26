#
"""去重域命令：``dedupe.*``（看重复组 / 手动跑一轮 / 重读规则 / 清理重复项）。

为什么需要手动入口
------------------
自动链路已经接好了：``ImportService.assets_imported`` → ``DedupeService.run()``
（装配层接的，见 ``service/__init__.py``）。但自动化有两个盲点：

* 改完 ``dedupe_rules`` 之后，**旧的绑定**要等下一轮导入才被重算 ——
  ``dedupe.run`` 立刻重算一遍；
* 规则里把某个源改成「不参与去重」之后，上一轮打上的标签还挂着 ——
  同样靠 ``dedupe.run`` 撤掉（服务是"同步"语义：期望状态与现有绑定做差集）；
* 上面两条都是"增量自愈"；要是连自己算的旧结果都不想信（改过哈希算法、
  怀疑标签挂错了、想彻底清一遍重来），用 ``dedupe.rebuild``：**重读规则 +
  把派生结果清空 + 重算一轮**。

还有一条**只有手动**的路：``dedupe.clean`` —— ``run`` 永远只打标签、不删东西，
真要「把多余的那份收走」就是这条。它把每组的非保留项送进**回收站**（软删，
保留期内 ``trash.restore`` 能捞回来），然后自动跑一轮全源同步让派生组退役、
保留者的系统标签撤掉。``--dry_run`` 只出计划不写库。

线程语义
--------
``run`` 直接调服务（同步执行、跑在 IPC 线程上）：它只写库、只发
``duplicates_changed``（订阅方按跨线程处理），不碰属主线程状态。这与
``RepositoryAssetActions`` 在导入 worker 线程里打标签是同一套做法。
一轮的开销是两次扫描（分组 + 绑定），与资产总数成线性。

``clean`` 多一步写资产：删走 ``asset_ops_service.trash``（服务层写入口），
因为它要发 ``assets_changed`` —— 跟界面里点「删除」是同一条路。大批量清理
占 IPC 线程的时间 = 分组扫描 + 逐条撤标签 + 一次软删 + 一轮同步。
"""

from __future__ import annotations

from typing import Any, Optional

from ..command import CommandRegistry
from ..command.exceptions import BadRequest
from albuswall.core import Container

from ..progress import report
from ._namespace import register_namespace
from ._params import as_int, flag, opt

__all__: list[str] = []


def _row(asset: Any) -> dict[str, Any]:
    """一条重复项（命令行 / 脚本只关心"谁和谁重"与"保留谁"）。"""
    return {
        "asset_uuid": str(asset.uuid),
        "file_path": asset.file_path,
        "source_id": asset.source_id,
        "file_hash": asset.file_hash,
        "file_size": asset.file_size,
    }


def _rules_help() -> dict[str, Any]:
    """去重规则的字段参考（``dedupe.rules-help`` 的返回值）。

    条件组直接引用导入规则的同一份说明文字？两处各自写一份会漂移，所以这里
    只写"它们和导入规则一样"并给出同样的键；动作是自己的一套。
    """
    return {
        "stored_in": "ingest_source.dedupe_rules（JSON 数组，每个元素是一条规则）",
        "how_to_write": (
            "source.create --dedupe_rules '<json>' / --dedupe_rules_file <path>；"
            "source.update <id> --dedupe_rules '<json>'（整份替换，[] = 清空）"
        ),
        "apply_when": (
            "每个导入轮次结束后自动跑一轮（装配层把 ImportService.assets_imported"
            " 接到 DedupeService.run）；规则只在启动时读一次，改完用"
            " dedupe.reload-rules 让快照重读（装配层也把 source_changed 接了上去）"
        ),
        "compare_scope": (
            "同源内比较：按 source_id 分组，组内再按 (file_hash, file_size) 找重复"
        ),
        "default_behaviour": (
            "没有规则 / 没命中 = 参与去重；同组每个资产打 __system__/duplicate，"
            "按「优先保留」选中的那一个再打 __system__/keep"
        ),
        "rule": {
            "name": {"type": "str", "optional": True,
                     "format": "只用于日志 / 排错，不参与匹配"},
            "match": {
                "type": "object", "optional": True,
                "format": "触发条件（与 import_rules 同一套）；缺省 = 命中该源"
                          "全部资产。三个键之间是 AND，一个键内多个模式之间是 OR",
                "keys": {
                    "parent_dirs": {
                        "type": "list[str]",
                        "format": "glob，文件所在父目录（相对 source_path）；"
                                  "任一祖先目录命中即算命中",
                        "example": '["raw", "tmp/*"]',
                    },
                    "names": {
                        "type": "list[str]",
                        "format": "glob，文件逻辑名（去尾缀），区分大小写",
                        "example": '["tmp-*"]',
                    },
                    "suffixes": {
                        "type": "list[str]",
                        "format": "尾缀，带不带前导点都行，大小写不敏感",
                        "example": '[".png", ".jpg"]',
                    },
                },
            },
            "dedupe": {
                "type": "bool", "optional": True,
                "format": "命中的资产是否参与去重（默认 true）。写 false 就是"
                          "「这个目录 / 这类文件别去重」",
                "example": "false",
            },
            "tags": {
                "type": "list[str]", "optional": True,
                "format": "判为重复时**每个**重复项都打的标签（parent/child 路径；"
                          "默认 [\"__system__/duplicate\"]）。写 [] 表示这个源"
                          "一个标签都不打",
                "example": '["__system__/duplicate"]',
            },
            "keep_tags": {
                "type": "list[str]", "optional": True,
                "format": "「优先保留」那一个**额外**打的标签（默认"
                          " [\"__system__/keep\"]）",
                "example": '["__system__/keep"]',
            },
        },
        "keep_priority": (
            "同组选「优先保留」：先选逻辑名（不带尾缀）末尾**没有**「（数字）」"
            "结构的；再选名字长的；再按目录 / uuid 兜底（只为确定性）"
        ),
        "examples": [
            {
                "name": "raw-no-dedupe",
                "match": {"parent_dirs": ["raw"]},
                "dedupe": False,
            },
            {
                "match": {"suffixes": [".png"]},
                "tags": ["__system__/duplicate"],
                "keep_tags": ["__system__/keep"],
            },
        ],
        "inspect": "dedupe.rules [source_id] 查看规则与摘要；dedupe.groups 看当前重复组",
    }


def setup(registry: CommandRegistry, container: Container) -> None:
    dedupe_service = container.require("dedupe_service")
    # 作业登记处（可选：最小装配 / 单测里没有它 → async 入口报一条清楚的错，
    # 而不是整域消失）。清理还是那条清理，只是换个入口问。
    jobs = container.get("job_service")

    @registry.command(
        "dedupe.run",
        help_="立刻跑一轮去重（重新分组 → 打 / 撤系统标签；幂等）",
        params=(
            opt("source_id", type=int, default=None,
                help="只处理这个源（省略 = 全部源）"),
        ),
    )
    def dedupe_run(source_id: Optional[int] = None) -> dict[str, Any]:
        """跑一轮去重，返回这一轮的规模。

        ``added`` / ``removed`` 都是 0 说明库里已经是最新状态（幂等）。
        """
        sources = None
        if source_id is not None:
            sources = [as_int(source_id, field="source_id", minimum=0)]
        return dedupe_service.run(sources)

    @registry.command(
        "dedupe.rebuild",
        help_="强制重建去重结果（重读规则 → 清空派生组与标签绑定 → 重算一轮）",
        params=(
            opt("source_id", type=int, default=None,
                help="只重建这个源（省略 = 全部源；指定源时不清空派生组）"),
        ),
    )
    def dedupe_rebuild(source_id: Optional[int] = None) -> dict[str, Any]:
        """强制重建：把上一轮的派生结果当作不存在，从库里重新算一遍。

        与 ``dedupe.run`` 的差别（日常跑 ``run`` 就够 —— 它是差集语义、会自愈）：

        * **重读规则**：``dedupe_rules`` 平时只在启动 / ``source_changed`` 时读
          进内存快照，改过库之后要先重读；
        * **先清空**：派生组（uuid5 的那批）硬删、归服务管的标签绑定全撤 ——
          然后照常跑一轮。用户自己建的组不受影响。

        返回的 ``purged_groups`` 是清掉的派生组数；其余计数是这一轮重建的规模
        （``groups`` 重复组数、``added`` / ``removed`` 标签绑定、
        ``groups_created`` / ``members_added`` … 组与成员）。
        """
        sources = None
        if source_id is not None:
            sources = [as_int(source_id, field="source_id", minimum=0)]
        return dedupe_service.rebuild(sources)

    @registry.command(
        "dedupe.clean",
        help_="清理重复项：每组留下「优先保留」那条，其余送进回收站（保留期内可恢复）",
        params=(
            opt("source_id", type=int, default=None,
                help="只清理这个源（省略 = 全部源）"),
            flag("dry_run", help="只出计划不写库（会删哪些、保留谁、能回收多少）"),
            opt("limit", type=int, default=None,
                help="本轮最多删多少条（省略 = 不限）"),
        ),
    )
    def dedupe_clean(
            source_id: Optional[int] = None,
            dry_run: bool = False,
            limit: Optional[int] = None,
    ) -> dict[str, Any]:
        """清理：动资产集合的唯一入口（``run`` 只打标签，不删东西）。

        * 判"谁是重复、保留谁"与 ``dedupe.run`` **同一套口径**（同一份分组 +
          同一套规则 + 同一个 ``pick_keep``），所以不会出现"标签说保留 A、清理
          却删了 A"；
        * 被删的那些**不是硬删**：走 ``AssetOpsService.trash`` 进回收站，文件由
          回收站保留期清掉（默认 30 天），期间 ``trash.restore`` 可恢复；
        * 收尾会自动跑一轮**全源**同步：组里只剩一条就不再算重复 → 派生组退役、
          保留者身上的 ``duplicate`` / ``keep`` 一并撤掉（它确实不再是重复项了）。

        想先看再删：``--dry_run`` 一步都不写，只回计划（``items``）。

        进度：清理过程中的四个阶段（分组 → 撤标签 → 送回收站 → 同步）会走
        **多段回传**报到客户端（``albuswall.cli.progress``），终端上画成一行
        进度条；非终端 / 没人听时是空操作。
        """
        sources = None
        if source_id is not None:
            sources = [as_int(source_id, field="source_id", minimum=0)]
        batch = None if limit is None else as_int(
            limit, field="limit", minimum=1)
        return dedupe_service.clean(
            sources, dry_run=bool(dry_run), limit=batch, progress=report)

    @registry.command(
        "dedupe.clean-async",
        help_="把清理交给后台作业（立刻返回 job_id，之后 job status / job wait 看它）",
        params=(
            opt("source_id", type=int, default=None,
                help="只清理这个源（省略 = 全部源）"),
            opt("limit", type=int, default=None,
                help="本轮最多删多少条（省略 = 不限）"),
        ),
    )
    def dedupe_clean_async(
            source_id: Optional[int] = None,
            limit: Optional[int] = None,
    ) -> dict[str, Any]:
        """``dedupe.clean`` 的**作业入口**：提交完立刻走人，不占着连接等。

        与 ``dedupe.clean``（连着等 + 进度条）是同一个 ``DedupeService.clean``，
        只换了进度出口：那边写成 IPC 中间帧，这边记在作业记录上等人来问。

        返回作业快照（``job_id`` / ``state``）；之后::

            albuswall job status <job_id>     # 状态 / 进度 / 结果
            albuswall job wait   <job_id>     # 阻塞等跑完（照样有进度条）
            albuswall job list                # 最近提交过什么
        """
        if jobs is None:                     # pragma: no cover - 装配缺失
            raise BadRequest("job_service is not wired in this instance")
        sources = None
        if source_id is not None:
            sources = [as_int(source_id, field="source_id", minimum=0)]
        batch = None if limit is None else as_int(
            limit, field="limit", minimum=1)
        snapshot = jobs.submit(
            "dedupe.clean",
            lambda progress: dedupe_service.clean(
                sources, limit=batch, progress=progress),
            params={"source_id": source_id, "limit": batch},
        )
        return snapshot.to_dict()

    @registry.command(
        "dedupe.groups",
        help_="列出当前的重复组（只读：不打标签、不写库）",
        params=(
            opt("source_id", type=int, default=None,
                help="只看这个源（省略 = 全部源）"),
            flag("flat", help="摊平成一行一条（默认按组嵌套）"),
        ),
    )
    def dedupe_groups(
            source_id: Optional[int] = None,
            flat: bool = False,
    ) -> Any:
        """当前的重复组。

        口径与 ``dedupe.run`` 完全一致（同一次分组扫描 + 同一套规则过滤），
        所以这里出现的资产就是 ``run`` 会打上「重复」标签的那批。分组只比
        **同源内**的资产。
        """
        sources = None
        if source_id is not None:
            sources = [as_int(source_id, field="source_id", minimum=0)]

        groups = dedupe_service.duplicate_groups(sources)
        if flat:
            return [_row(asset) for group in groups for asset in group]

        from albuswall.common.constants.dedupe import dedupe_group_uuid
        from albuswall.service.dedupe import pick_keep
        from albuswall.service.rule_match import AssetAddress

        rows: list[dict[str, Any]] = []
        for index, group in enumerate(groups):
            keep = pick_keep([
                (asset, AssetAddress.from_asset(asset)) for asset in group
            ])
            rows.append({
                "group": index,
                "size": len(group),
                "group_uuid": None if keep is None else str(
                    dedupe_group_uuid(
                        int(keep.source_id or 0), str(keep.file_hash),
                        int(keep.file_size or 0))),
                "keep": None if keep is None else str(keep.uuid),
                "assets": [_row(asset) for asset in group],
            })
        return rows

    @registry.command(
        "dedupe.status",
        help_="去重现状：重复组数 / 重复资产数 / 生效的规则快照",
        params=(),
    )
    def dedupe_status() -> dict[str, Any]:
        """一行看的摘要（等价于 ``dedupe.groups`` 的计数 + 规则快照状态）。"""
        groups = dedupe_service.duplicate_groups()
        return {
            "groups": len(groups),
            "assets": sum(len(group) for group in groups),
            "rules": dedupe_service.dedupe_rules.describe(),
        }

    @registry.command(
        "dedupe.reload-rules",
        help_="重新加载全部源的去重规则（规则只在启动时读一次，改完要调这里）",
        params=(),
    )
    def dedupe_reload_rules() -> dict[str, Any]:
        """重读 ``ingest_source.dedupe_rules``。

        装配层已经把 ``source_changed`` 接到了同一个方法，所以正常改配置不需要
        手动调；这条留给"直接改库"之后的刷新。
        """
        dedupe_service.reload_rules()
        return {"reloaded": True, "rules": dedupe_service.dedupe_rules.describe()}

    @registry.command(
        "dedupe.rules",
        help_="查看某个源当前生效的去重规则（原文 + 人话摘要）",
        params=(
            opt("source_id", type=int, default=None,
                help="导入源 id（省略 = 全部源的条数摘要）"),
        ),
    )
    def dedupe_rules(source_id: Optional[int] = None) -> Any:
        """某个源的去重规则：原样返回 + 「条件 → 动作」摘要。

        摘要与 ``DedupeRule.describe_*`` 同一份实现（命令行与日志口径一致）。
        """
        from albuswall.service.dedupe import DedupeRuleSet

        sources = container.get("source_service")
        if sources is None:                     # pragma: no cover - 装配缺失
            raise BadRequest("source_service is not wired in this instance")

        def _describe(source: Any) -> dict[str, Any]:
            rule_set = DedupeRuleSet.from_json(source.dedupe_rules)
            return {
                "source_id": source.id,
                "count": len(rule_set.rules),
                "rules": list(source.dedupe_rules),
                "description": [
                    {
                        "name": rule.name,
                        "conditions": rule.describe_conditions(),
                        "actions": rule.describe_actions(),
                    }
                    for rule in rule_set.rules
                ],
                "managed_tags": list(rule_set.managed_tags()),
            }

        if source_id is None:
            return [
                _describe(source) for source in sources.list_sources()
            ]
        wanted = as_int(source_id, field="source_id", minimum=0)
        source = sources.get_source(wanted)
        if source is None:
            raise BadRequest(f"no source with id {wanted}")
        return _describe(source)

    @registry.command(
        "dedupe.rules-help",
        help_="去重规则怎么写：字段参考 + 示例（--field 可下钻到某一项）",
        params=(
            opt("field", default=None,
                help="只看某一项（如 match.parent_dirs / tags / keep_tags）"),
        ),
    )
    def dedupe_rules_help(field: Optional[str] = None) -> dict[str, Any]:
        """去重规则的完整字段参考（写规则时的唯一入口）。

        条件组（``parent_dirs`` / ``names`` / ``suffixes``）与导入规则**逐字
        同一套**（共用 ``service/rule_match.py``）；动作只有三样：
        ``dedupe`` / ``tags`` / ``keep_tags``。
        """
        reference = _rules_help()
        wanted = (field or "").strip()
        if not wanted:
            return reference
        node: Any = dict(reference)
        node.update(reference["rule"])
        for part in [item for item in wanted.split(".") if item]:
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, dict) and "keys" in node and isinstance(
                    node["keys"], dict) and part in node["keys"]:
                node = node["keys"][part]
            else:
                raise BadRequest(f"unknown field: {wanted!r} (try --field match)")
        return {"field": wanted, "detail": node}

    register_namespace(
        registry, "dedupe",
        help_=(
            "去重命令入口：看重复组 / 手动跑一轮 / 重读规则 / 清理重复项"
            "（dedupe <sub> ...）"
        ),
        hint=(
            "重复项会自动挂上 __system__/duplicate 标签（相册页底部那一栏）；"
            "要真的删掉多余的那份用 dedupe clean（先进回收站，先看用 --dry_run）"
        ),
    )
