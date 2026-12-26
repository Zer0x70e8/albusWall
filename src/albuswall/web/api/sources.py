#
"""``api/sources`` —— 导入源域：列表 / 详情 / 建 / 改 / 删。

表单与 DTO 之间的桥**不在这里重写**：读用 ``dto.source.command.form_from_source``
（已经是"读模型 → 扁平表单"的唯一实现），写用 ``IngestSourceForm.to_trigger_config``
（存储形态 ``trigger_config`` 的唯一出口）。本模块只做两件事：

1. 把 JSON 请求体收成一份 ``IngestSourceForm``（字段一一对应，名字与 Qt 表单控件
   的字段名一致 —— 见 ``ui/presenter/source_form.py``）；
2. 把表单送进 ``SourceService``，写路径排队回主循环线程。

所以「表单里有哪些字段」这件事只有一个地方定义（``IngestSourceForm``），Web 这一层
跟着它走，不另造一套命名。

``disabled`` 不在表单里（见 ``IngestSourceForm`` 的 docstring：它是配置层开关，与
任何控件都不对应）。本模块按同一口径处理：它**只在** PATCH 请求体里单独出现时才
算数，不参与表单合并。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from albuswall.dto.source.command import (
    IngestSourceCreate,
    IngestSourceForm,
    IngestSourceUpdate,
    dedupe_rules_from_text,
    form_from_source,
    import_rules_from_text,
)
from albuswall.dto.sentinel import UNSET

from . import domain_errors, jsonable, read, write

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["SourceFormBody", "install"]

#: 表单里**参与合并**的字段名（与 ``IngestSourceForm`` 的字段一一对应）。
_FORM_FIELDS: tuple[str, ...] = (
    "title",
    "description",
    "tags",
    "source_path",
    "file_types",
    "import_rules",
    "dedupe_rules",
    "file_type_check",
    "subfolder_recursion",
    "subfolder_recursion_depth",
    "scheduled_enabled",
    "update_mode",
    "scheduled_time",
    "scheduled_interval",
    "device_trigger_enabled",
    "device",
    "auto_mount",
    "mount_point",
    "fs_type",
    "mount_options",
)


class SourceFormBody(BaseModel):
    """导入源表单的请求体（字段名与 ``IngestSourceForm`` 一致）。

    所有字段都有默认值：``POST`` 只需要 ``title`` + ``source_path``，
    ``PATCH`` 只带要改的那几个（``model_fields_set`` 决定改了哪些）。
    """

    title: str = ""
    description: str = ""
    tags: list[str] = []
    source_path: str = ""
    #: 后缀白名单；也接受逗号分隔的一串文本（界面里的单行输入框就是那样）。
    file_types: list[str] | str = []
    #: 导入规则：JSON 数组（对象数组）或它的文本形态（界面用文本框编辑）。
    import_rules: list[Any] | str = []
    #: 去重规则：同上（形态与 ``import_rules`` 一致，语义见
    #: ``service/dedupe/rules.py``）。
    dedupe_rules: list[Any] | str = []
    file_type_check: str = "suffix"
    subfolder_recursion: bool = False
    subfolder_recursion_depth: int | None = None
    scheduled_enabled: bool = False
    update_mode: str = "scheduled_time"
    scheduled_time: str | None = None
    scheduled_interval: str | None = None
    device_trigger_enabled: bool = False
    device: str | None = None
    auto_mount: bool = False
    mount_point: str | None = None
    fs_type: str | None = None
    mount_options: str | None = None
    disabled: bool | None = None


def install(app: Any, container: "Container") -> None:
    """把导入源域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api", tags=["sources"])

    @router.get("/sources")
    def list_sources() -> list[dict[str, Any]]:
        """所有导入源（含表单字段与此刻的可用性）。"""
        sources = read(container, "source_service")
        states = _availability(container)
        return [_payload(source, states) for source in sources.list_sources()]

    @router.get("/sources/{source_id}")
    def get_source(source_id: int) -> dict[str, Any]:
        """单个导入源。"""
        sources = read(container, "source_service")
        source = sources.get_source(source_id)
        if source is None:
            raise HTTPException(
                status_code=404, detail=f"no source with id {source_id}")
        return _payload(source, _availability(container))

    @router.post("/sources", status_code=201)
    def create_source(body: SourceFormBody) -> dict[str, Any]:
        """新建导入源。"""
        sources = read(container, "source_service")
        with domain_errors():
            # 请求体 → 表单这一步也在 ``domain_errors()`` 里：``import_rules``
            # 写成坏 JSON 时 :func:`~albuswall.dto.source.command.import_rules_from_text`
            # 抛 ``ValueError``，它的消息就是给界面那个 textarea 看的 400 文案。
            form = _form_from_body(body, base=None)
            new_id = write(container, lambda: sources.create(IngestSourceCreate(
                title=form.title,
                source_path=form.source_path,
                description=form.description or None,
                tags=list(form.tags),
                device=form.device or None,
                mount_point=form.mount_point or None,
                fs_type=form.fs_type or None,
                mount_options=form.mount_options or None,
                auto_mount=bool(form.auto_mount),
                file_type_check=form.file_type_check,
                file_types=list(form.file_types),
                import_rules=list(form.import_rules),
                dedupe_rules=list(form.dedupe_rules),
                subfolder_recursion=bool(form.subfolder_recursion),
                subfolder_recursion_depth=form.subfolder_recursion_depth,
                trigger_config=form.to_trigger_config(),
                disabled=bool(body.disabled),
            )))
        return {"id": new_id}

    @router.patch("/sources/{source_id}")
    def patch_source(source_id: int, body: SourceFormBody) -> dict[str, Any]:
        """改导入源（只改传了的字段，其余保持当前值）。

        PATCH 的合并做法是「读当前 → 解成表单 → 覆盖传了的字段 → 整份写回」：
        ``trigger_config`` 是复合字段（由 5 个扁平字段组装），要改其中一行只能
        先把整份表单凑齐，否则会把另外几行的值抹成默认。
        """
        sources = read(container, "source_service")
        source = sources.get_source(source_id)
        if source is None:
            raise HTTPException(
                status_code=404, detail=f"no source with id {source_id}")
        with domain_errors():
            # 与 POST 同一条理由：坏 JSON 的 ``ValueError`` 要变成 400 而不是 500。
            form = _form_from_body(body, base=form_from_source(source))

            patch = IngestSourceUpdate(
                title=form.title,
                description=form.description or None,
                tags=list(form.tags),
                source_path=form.source_path,
                device=form.device or None,
                mount_point=form.mount_point or None,
                fs_type=form.fs_type or None,
                mount_options=form.mount_options or None,
                auto_mount=bool(form.auto_mount),
                file_type_check=form.file_type_check,
                file_types=list(form.file_types),
                import_rules=list(form.import_rules),
                dedupe_rules=list(form.dedupe_rules),
                subfolder_recursion=bool(form.subfolder_recursion),
                subfolder_recursion_depth=form.subfolder_recursion_depth,
                trigger_config=form.to_trigger_config(),
                disabled=(
                    bool(body.disabled) if "disabled" in body.model_fields_set
                    else UNSET),
            )
            write(container, lambda: sources.update(source_id, patch))
        updated = read(container, "source_service").get_source(source_id)
        if updated is None:
            raise HTTPException(
                status_code=404, detail=f"no source with id {source_id}")
        return _payload(updated, _availability(container))

    @router.delete("/sources/{source_id}")
    def delete_source(source_id: int) -> dict[str, Any]:
        """删导入源（后台清理由源回收服务接手，这里只发删除命令）。"""
        sources = read(container, "source_service")
        with domain_errors():
            write(container, lambda: sources.delete(source_id))
        return {"source_id": source_id, "deleted": True}

    app.include_router(router)


# ===========================================================================
# 内部
# ===========================================================================

def _payload(source: Any, states: dict[int, str]) -> dict[str, Any]:
    """导入源 → JSON：原始 DTO + 扁平表单 + 此刻可用性。"""
    form = form_from_source(source)
    payload = jsonable(source)
    payload["form"] = jsonable(form)
    payload["availability"] = states.get(source.id)
    return payload


def _availability(container: "Container") -> dict[int, str]:
    """源 id → 此刻可用性字符串（服务缺席 / 失败时给空表，不拦列表）。"""
    service = container.get("availability_service")
    getter = getattr(service, "source_states", None)
    if not callable(getter):
        return {}
    try:
        return {int(key): _state_value(value)
                for key, value in getter().items()}
    except Exception:  # noqa: BLE001 - 可用性只是提示，读不到就整列留空
        return {}


def _state_value(value: Any) -> str:
    """``SourceAvailability`` → 字符串（枚举给 ``.value``，已经是字符串就用它）。"""
    raw = getattr(value, "value", value)
    return str(raw)


def _form_from_body(
        body: SourceFormBody,
        *,
        base: IngestSourceForm | None,
) -> IngestSourceForm:
    """请求体 → ``IngestSourceForm``。

    ``base`` 为 ``None``（POST）时用表单默认值；给了（PATCH）时先取 ``base`` 的
    每个字段，再覆盖请求体里**出现过**的那些（``model_fields_set``）。
    """
    given = body.model_fields_set
    values: dict[str, Any] = {}
    for name in _FORM_FIELDS:
        if name in given or base is None:
            values[name] = getattr(body, name)
        else:
            values[name] = getattr(base, name)

    values["file_types"] = _as_str_list(values["file_types"])
    values["tags"] = _as_str_list(values["tags"])
    values["import_rules"] = _as_rules(values["import_rules"])
    values["dedupe_rules"] = _as_rules(
        values["dedupe_rules"], parser=dedupe_rules_from_text,
    )
    return IngestSourceForm(**values)


def _as_str_list(value: Any) -> list[str]:
    """``["jpg","png"]`` / ``"jpg, png"`` → 列表（去空白、丢空项）。"""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.replace("\n", ",").split(",")
    else:
        parts = list(value)
    return [str(part).strip() for part in parts if str(part).strip()]


def _as_rules(
        value: Any,
        *,
        parser: Any = import_rules_from_text,
) -> list[dict[str, Any]]:
    """规则列：JSON 文本 → 对象数组（坏 JSON 抛 ``ValueError`` → 400）。

    ``parser`` 决定解析哪一列（``import_rules`` / ``dedupe_rules``）：
    两列形状相同，错误消息里写的是各自的名字。
    """
    if isinstance(value, str):
        return parser(value)
    if value is None:
        return []
    return list(value)
