# test_dual_render_candidate: 「默认候选 + 自定义」这一格（候选 / 自己填两态）。

"""``KIND_CANDIDATE`` 押两件事：**模式是值的推论**、**两档互相让位**。

1. 值等于候选之一 → 候选模式：下拉停在那一项，输入框禁用且清空；
2. 值不在候选里（含空串）→ 自定义模式：勾选框勾上，输入框可编辑；
3. 勾选框只是**入口**：勾上时把候选文本搬进输入框（从这里改起），勾回去就丢掉
   自定义文本、值回到候选；
4. 点开编辑器改完（改文本 / 换候选）→ 提交写回的是**一段文本**；
5. 没有候选（``options=()``）时只剩输入框：勾选框与下拉都收起来。

值是一段 ``str`` —— 不另存"模式"这一维（见 :data:`~.spec.KIND_CANDIDATE`），
所以第 1/2 条同时就是"重画之后模式不会漂"的断言。
"""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

#: 候选清单（演示数据里的 ``theme`` 用的也是这三项）。
_OPTIONS = ("跟随系统", "浅色", "深色")


def _layout(drd, **spec_kwargs):
    """说明槽 + 一格候选字段（``options`` 缺省就是 :data:`_OPTIONS`）。"""
    spec_kwargs.setdefault("options", _OPTIONS)
    return (
        drd.GridSpec("", 0, 0, 3, 1, drd.KIND_LABEL, text="主题："),
        drd.GridSpec("theme", 3, 0, 9, 1, drd.KIND_CANDIDATE, **spec_kwargs),
    )


def _candidate_spec(drd, view, index=None):
    """这一行里那个候选字段的 spec。"""
    layout = view.render_delegate.layout_of(
        index if index is not None else view.model().index(0, 0)
    )
    return next(spec for spec in layout if spec.kind == drd.KIND_CANDIDATE)


def _field(view, drd, pixels):
    """离屏渲染器里的那个字段（先抓一帧，保证它确实被 prepare 过）。"""
    pixels.grab(view)
    field = view.render_delegate.components[drd.KIND_CANDIDATE].widget
    assert isinstance(field, drd.CandidateField)
    return field


# -------------------------------------------------------------- 值 -> 模式 --
def test_a_candidate_value_puts_the_field_in_candidate_mode(
    make_view, pixels, drd
) -> None:
    """值在候选里：下拉选中它、输入框禁用且清空 —— 一档只有一个编辑面。"""
    view, _model = make_view(_layout(drd), {"theme": "深色"})
    field = _field(view, drd, pixels)

    assert field.options == _OPTIONS
    assert field.custom.isChecked() is False
    assert field.combo.currentText() == "深色"
    assert field.combo.isEnabled() is True
    assert field.edit.isEnabled() is False
    assert field.edit.text() == ""
    assert field.value() == "深色"


def test_a_value_outside_the_candidates_means_custom_mode(
    make_view, pixels, drd
) -> None:
    """值不在候选里：勾选框勾上、输入框可编辑 —— 自己填的那一段就是值。"""
    view, _model = make_view(_layout(drd), {"theme": "深色（高对比）"})
    field = _field(view, drd, pixels)

    assert field.custom.isChecked() is True
    assert field.edit.isEnabled() is True
    assert field.edit.text() == "深色（高对比）"
    assert field.combo.isEnabled() is False
    assert field.value() == "深色（高对比）"


def test_an_empty_value_is_custom_mode(make_view, pixels, drd) -> None:
    """``None`` / 空串不是候选 —— 落到自定义模式，输入框空着等人填。"""
    view, _model = make_view(_layout(drd), {"theme": None})
    field = _field(view, drd, pixels)

    assert field.custom.isChecked() is True
    assert field.edit.text() == ""
    assert field.value() == ""


def test_without_candidates_only_the_text_box_remains(qapp, drd) -> None:
    """``options=()``：候选那一档不存在，勾选框与下拉都收起来，值就是文本。"""
    component = drd.default_components()[drd.KIND_CANDIDATE]
    field = component.widget
    assert isinstance(field, drd.CandidateField)
    spec = drd.GridSpec("theme", 0, 0, 9, 1, drd.KIND_CANDIDATE)
    try:
        component.write_widget(field, "随便写", spec)
        assert field.options == ()
        # isVisibleTo：离屏渲染器自己没 show，直接问 isVisible() 永远是 False
        assert field.custom.isVisibleTo(field) is False
        assert field.combo.isVisibleTo(field) is False
        assert field.edit.isEnabled() is True
        assert field.edit.text() == "随便写"
        assert field.value() == "随便写"
    finally:
        field.deleteLater()


# ------------------------------------------------------------- 模式切换 --
def test_switching_the_mode_moves_the_value(qapp, drd) -> None:
    """勾上 = 从候选改起（文本搬进输入框）；勾回去 = 丢掉自定义文本。

    勾选框右侧的文字来自 ``GridSpec.text``（空 = 「自定义」）。
    """
    component = drd.default_components()[drd.KIND_CANDIDATE]
    field = component.widget
    assert isinstance(field, drd.CandidateField)
    spec = drd.GridSpec(
        "theme", 0, 0, 9, 1, drd.KIND_CANDIDATE, options=_OPTIONS, text="自己填"
    )
    try:
        component.write_widget(field, "浅色", spec)
        assert field.custom.text() == "自己填"
        assert field.combo.isEnabled() is True and field.edit.isEnabled() is False

        field.custom.setChecked(True)               # 进自定义模式
        assert field.edit.text() == "浅色"          # 从当前的候选改起
        assert field.combo.isEnabled() is False

        field.edit.setText("浅色（护眼）")
        assert field.value() == "浅色（护眼）"

        field.custom.setChecked(False)              # 回候选模式
        assert field.edit.text() == ""
        assert field.value() == "浅色"
    finally:
        field.deleteLater()


def test_input_is_blocked_in_candidate_mode(make_view, pixels, drd) -> None:
    """候选模式下的输入框不只是空的：它**禁用**（点不动、改不了）。"""
    view, _model = make_view(_layout(drd), {"theme": "跟随系统"})
    field = _field(view, drd, pixels)

    field.edit.setText("偷改的")                    # 直接写也改不到值
    assert field.value() == "跟随系统"


# --------------------------------------------------------------- 编辑器 --
def test_clicking_the_cell_opens_the_composite_editor(
    make_view, click, spec_rect, pixels, drd
) -> None:
    """命中 → 开的是整个复合字段（一个编辑器 = 勾选框 + 下拉 + 输入框）。"""
    view, model = make_view(_layout(drd), {"theme": "深色"})
    index = model.index(0, 0)
    spec = _candidate_spec(drd, view, index)
    rect = spec_rect(view, index, spec)

    click(view.viewport(), rect.center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(drd.CandidateField) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.geometry() == rect
    assert editor.value() == "深色"


def test_editing_the_custom_text_writes_it_back(
    make_view, click, spec_rect, pixels, drd
) -> None:
    """勾「自定义」再改文本 → 失焦提交，写回模型的是那段文本（``str``）。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    view, model = make_view(_layout(drd), {"theme": "深色"})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, _candidate_spec(drd, view, index)).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.CandidateField) if c.isVisible()][0]

    QTest.mouseClick(
        editor.custom, Qt.MouseButton.LeftButton, pos=editor.custom.rect().center()
    )
    pixels.wait(60)
    assert editor.custom.isChecked() is True
    assert editor.edit.isEnabled() is True
    assert editor.edit.text() == "深色"        # 勾上时从候选改起

    editor.edit.setText("深色（高对比）")
    view.setFocus()                            # 失焦提交
    pixels.wait(150)

    stored = model.index(0, 0).data(drd.DataRole)["theme"]
    assert stored == "深色（高对比）"
    assert isinstance(stored, str)


def test_switching_back_to_a_candidate_in_the_editor_writes_it_back(
    make_view, click, spec_rect, pixels, drd
) -> None:
    """编辑器里选回候选 → 提交的就是候选文本（自定义那段被丢掉）。"""
    view, model = make_view(_layout(drd), {"theme": "深色（高对比）"})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, _candidate_spec(drd, view, index)).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.CandidateField) if c.isVisible()][0]

    assert editor.custom.isChecked() is True
    editor.custom.setChecked(False)            # 回候选模式
    editor.combo.setCurrentIndex(2)            # 「深色」
    view.setFocus()
    pixels.wait(150)

    assert model.index(0, 0).data(drd.DataRole)["theme"] == "深色"


def test_the_preset_row_is_laid_out_by_the_baseline(drd) -> None:
    """预设行与其它预设共用一套基准线（说明槽 1 列、内容到底）。"""
    assert drd.check_layout(drd.PRESET_CANDIDATE) == ()
    caption, field = drd.PRESET_CANDIDATE
    assert caption.kind == drd.KIND_LABEL and caption.field == "theme"
    assert field.kind == drd.KIND_CANDIDATE and field.field == "theme"
    assert field.options  # 预设自带候选，否则它跟普通输入框没区别
