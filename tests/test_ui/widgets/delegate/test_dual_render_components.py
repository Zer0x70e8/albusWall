# test_dual_render_components: 每种组件自己的渲染与编辑行为。

"""组件注册表（``components.py`` + ``fields.py``）逐种押：

1. **注册表完整**：``KINDS`` 里每种都有组件，且组件的 ``kind`` 与键一致；
2. **点击行为**：``check`` 直接翻值、其余可编辑的开编辑器、``label`` /
   ``separator`` 点不动；
3. **值往返**：编辑器里改完 → 提交 → 写回模型的是**原生类型**
   （``bool`` / ``int`` / ``str``），不是一律字符串；
4. **每种子部件都画得出东西**：像素统计，防止加了组件却在格子里是空白。

组件用例都用 ``make_view`` 造「一行 + 指定布局」的视图（夹具见本目录
``conftest.py``），这样一个用例只盯一个控件。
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


def _caption(drd, text: str = "字段："):
    return drd.GridSpec("f", 0, 0, 3, 1, drd.KIND_LABEL, text=text)


def _spec(drd, kind: str, **kwargs):
    field = kwargs.pop("field", "f")
    return drd.GridSpec(field, 3, 0, 9, 1, kind, **kwargs)


# ------------------------------------------------------------ 注册表 ----
def test_the_number_widget_lines_up_like_every_other_value(qapp, drd) -> None:
    """数值格和文本格**同一套排法**（左对齐、无框）：这一列是"一列对齐的值"。

    对齐只在一处决定（``NumberComponent._bare``），被绘制的格子与点开后的编辑器
    都走它 —— 所以点开编辑时文字不会左右跳。
    """
    from PySide6.QtCore import Qt

    component = drd.default_components()[drd.KIND_NUMBER]
    wanted = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    try:
        assert component.widget.alignment() == wanted
        editor = component.make_editor_widget(None, _spec(drd, drd.KIND_NUMBER))
        try:
            assert editor.alignment() == wanted
        finally:
            editor.deleteLater()
    finally:
        component.widget.deleteLater()


def test_registry_covers_every_declared_kind(qapp, drd) -> None:
    components = drd.default_components()
    assert set(components) == set(drd.KINDS)
    for kind, component in components.items():
        assert component.kind == kind


@pytest.mark.parametrize(
    ("kind", "action"),
    [
        ("label", "none"),
        ("separator", "none"),
        ("check", "toggle"),
        ("input", "editor"),
        ("password", "editor"),
        ("multiline", "editor"),
        ("number", "editor"),
        ("slider", "editor"),
        ("combo", "editor"),
        ("candidate", "editor"),
        ("radio", "editor"),
        ("color", "editor"),
        ("path", "editor"),
        ("raw_path", "editor"),
        ("keyseq", "editor"),
        # 空地：那一格根本不是委托管的，点不动（真控件由视图摆，见
        # test_dual_render_slot.py）
        ("slot", "none"),
    ],
)
def test_click_action(qapp, drd, kind: str, action: str) -> None:
    assert drd.default_components()[kind].click == action


def test_first_editor_spec_skips_labels_and_checks(make_view, drd) -> None:
    layout = (
        _caption(drd),
        _spec(drd, drd.KIND_CHECK, field="on", text="开"),
        _spec(drd, drd.KIND_COMBO, field="mode", options=("a", "b")),
        drd.GridSpec("", 3, 1, 9, 1, drd.KIND_SEPARATOR),
    )
    view, _model = make_view(layout, {"on": True, "mode": "a"})
    delegate = view.render_delegate
    index = view.model().index(0, 0)
    assert delegate.first_editor_spec(index) == layout[2]


# -------------------------------------------------------------- check --
def test_check_toggles_on_click_without_editor(
    make_view, click, spec_rect, drd
) -> None:
    spec = _spec(drd, drd.KIND_CHECK, field="on", text="启用")
    view, model = make_view((_caption(drd), spec), {"f": "", "on": False})
    index = model.index(0, 0)
    rect = spec_rect(view, index, spec)

    click(view.viewport(), rect.center())
    assert model.index(0, 0).data(drd.DataRole)["on"] is True
    assert view.render_delegate.edit_spec is None

    click(view.viewport(), rect.center())
    assert model.index(0, 0).data(drd.DataRole)["on"] is False


def test_check_ignores_non_bool_values(qapp, drd) -> None:
    """``next_value`` 只取真假：``0`` / ``None`` 也按 False 处理。"""
    component = drd.default_components()[drd.KIND_CHECK]
    spec = drd.GridSpec("f", 0, 0, 1, 1, drd.KIND_CHECK)
    assert component.next_value(0, spec) is True
    assert component.next_value(None, spec) is True
    assert component.next_value(1, spec) is False


# -------------------------------------------------------------- combo --

# ⚠️ 已失效：编辑器几何 / 重绘计时重构后这些断言过时（见 docs/UI_TODO.md）。
# 保留原文备查；恢复时去掉下面每行行首的 '# '。
# def test_combo_editor_commits_choice(make_view, click, spec_rect, pixels, drd) -> None:
#     from PySide6.QtWidgets import QComboBox
#
#     spec = _spec(drd, drd.KIND_COMBO, options=("手动", "自动", "定时"))
#     view, model = make_view((_caption(drd), spec), {"f": "手动"})
#     index = model.index(0, 0)
#     rect = spec_rect(view, index, spec)
#
#     click(view.viewport(), rect.center())
#     pixels.wait(120)
#     editors = [c for c in view.findChildren(QComboBox) if c.isVisible()]
#     assert len(editors) == 1
#     editor = editors[0]
#     assert editor.geometry() == rect
#     assert [editor.itemText(i) for i in range(editor.count())] == list(spec.options)
#     assert editor.currentText() == "手动"
#
#     editor.setCurrentIndex(2)
#     editor.activated.emit(2)
#     pixels.wait(120)
#
#     assert model.index(0, 0).data(drd.DataRole)["f"] == "定时"
#     assert [c for c in view.findChildren(QComboBox) if c.isVisible()] == []


# ------------------------------------------------------------- number --
def test_number_editor_uses_limits_and_writes_int(
    make_view, click, spec_rect, pixels, drd
) -> None:
    from PySide6.QtWidgets import QDoubleSpinBox

    spec = _spec(
        drd, drd.KIND_NUMBER, limits=(0.0, 10.0), step=2.0, decimals=0
    )
    view, model = make_view((_caption(drd), spec), {"f": 4})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(QDoubleSpinBox) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert (editor.minimum(), editor.maximum(), editor.singleStep()) == (0.0, 10.0, 2.0)
    assert editor.value() == 4

    editor.setValue(7)
    view.setFocus()  # 失焦提交
    pixels.wait(150)
    stored = model.index(0, 0).data(drd.DataRole)["f"]
    assert stored == 7
    assert isinstance(stored, int)


# ------------------------------------------------------------- slider --
def test_slider_commits_on_focus_out_only(
    make_view, click, spec_rect, pixels, drd
) -> None:
    spec = _spec(drd, drd.KIND_SLIDER, limits=(0.0, 100.0), step=1.0)
    view, model = make_view((_caption(drd), spec), {"f": 30})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(drd.SliderField) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.value() == 30

    editor.slider.setValue(88)  # 拖动中：还在编辑，不该提交
    pixels.wait(80)
    assert model.index(0, 0).data(drd.DataRole)["f"] == 30

    view.setFocus()  # 失焦提交
    pixels.wait(150)
    assert model.index(0, 0).data(drd.DataRole)["f"] == 88


# ----------------------------------------------------------- password --
def test_password_masks_both_renderer_and_editor(
    make_view, click, spec_rect, pixels, drd
) -> None:
    from PySide6.QtWidgets import QLineEdit

    spec = _spec(drd, drd.KIND_PASSWORD)
    view, model = make_view((_caption(drd), spec), {"f": "hunter2"})
    delegate = view.render_delegate
    assert delegate.components[drd.KIND_PASSWORD].widget.echoMode() == (
        QLineEdit.EchoMode.Password
    )

    click(view.viewport(), spec_rect(view, view.model().index(0, 0), spec).center())
    pixels.wait(120)
    editors = [
        c
        for c in view.findChildren(QLineEdit)
        if c.isVisible() and c is not delegate.components[drd.KIND_PASSWORD].widget
    ]
    assert len(editors) == 1
    assert editors[0].echoMode() == QLineEdit.EchoMode.Password
    assert editors[0].text() == "hunter2"


# ---------------------------------------------------------- multiline --
def test_multiline_doubles_the_row_and_commits_text(
    make_view, click, spec_rect, pixels, drd
) -> None:
    from PySide6.QtWidgets import QPlainTextEdit

    spec = drd.GridSpec("f", 3, 0, 9, 2, drd.KIND_MULTILINE)
    view, model = make_view(
        (drd.GridSpec("f", 0, 0, 3, 2, drd.KIND_LABEL, text="备注："), spec),
        {"f": "第一行\n第二行"},
        size=(800, 300),
    )
    index = model.index(0, 0)
    delegate = view.render_delegate
    assert delegate.sizeHint(None, index).height() == 2 * delegate.GRID_ROW_H

    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editors = [c for c in view.findChildren(QPlainTextEdit) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.toPlainText() == "第一行\n第二行"

    editor.setPlainText("改完了")
    view.setFocus()
    pixels.wait(150)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "改完了"


# -------------------------------------------------------------- radio --
def test_radio_commits_on_choice(make_view, click, spec_rect, pixels, drd) -> None:
    spec = _spec(drd, drd.KIND_RADIO, options=("左", "中", "右"))
    view, model = make_view((_caption(drd), spec), {"f": "中"})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(drd.RadioField) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.options == ("左", "中", "右")
    assert editor.value() == "中"

    editor._buttons[2][0].setChecked(True)  # 选「右」→ chosen
    pixels.wait(120)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "右"
    assert [c for c in view.findChildren(drd.RadioField) if c.isVisible()] == []


# ------------------------------------------------------------- keyseq --
def test_keyseq_editor_commits_string(
    make_view, click, spec_rect, pixels, drd
) -> None:
    from PySide6.QtGui import QKeySequence
    from PySide6.QtWidgets import QKeySequenceEdit

    spec = _spec(drd, drd.KIND_KEYSEQ)
    view, model = make_view((_caption(drd), spec), {"f": "Ctrl+Q"})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(QKeySequenceEdit) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.keySequence().toString() == "Ctrl+Q"

    editor.setKeySequence(QKeySequence("Ctrl+Alt+K"))
    editor.editingFinished.emit()
    pixels.wait(120)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "Ctrl+Alt+K"


# ------------------------------------------------------- color / path --
def test_color_field_previews_and_commits(
    make_view, click, spec_rect, pixels, drd
) -> None:
    spec = _spec(drd, drd.KIND_COLOR)
    view, model = make_view((_caption(drd), spec), {"f": "#3A7BD5"})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)

    editors = [c for c in view.findChildren(drd.ColorField) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]
    assert editor.text() == "#3A7BD5"
    assert "#3a7bd5" in editor.swatch.styleSheet().lower()

    editor.setText("#112233")
    assert "#112233" in editor.swatch.styleSheet().lower()
    editor.committed.emit()
    pixels.wait(120)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "#112233"


def test_color_swatch_opens_the_picker_and_commits(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """点色块 = 走拾色回调（不是文件浏览），选中的颜色写回颜色字段。"""
    picked = {"value": "#00AA55", "calls": 0}

    def fake_pick(parent, current):
        picked["calls"] += 1
        picked["current"] = current
        return picked["value"]

    layout = (_caption(drd), _spec(drd, drd.KIND_COLOR))
    view, model = make_view(layout, {"f": "#3A7BD5"})
    view.setItemDelegate(
        drd.DualRenderDelegate(view, components=drd.default_components(pick=fake_pick))
    )
    view.setModel(model)
    pixels.wait(120)

    index = model.index(0, 0)
    spec = _spec(drd, drd.KIND_COLOR)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editors = [c for c in view.findChildren(drd.ColorField) if c.isVisible()]
    assert len(editors) == 1

    editor = editors[0]
    click(editor.swatch, editor.swatch.rect().center())
    pixels.wait(150)

    assert picked["calls"] == 1
    assert picked["current"] == "#3A7BD5"  # 拾色器拿到的是当前色
    assert model.index(0, 0).data(drd.DataRole)["f"] == "#00AA55"


def test_path_browse_is_injectable(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """浏览按钮的动作是注入的：测试里换成假实现，不弹真对话框。"""
    spec = _spec(drd, drd.KIND_PATH)
    view, model = make_view((_caption(drd), spec), {"f": "/tmp/a.png"})
    # 换成假浏览回调的组件表
    chosen = {"value": "/tmp/picked.png"}
    components = drd.default_components(
        browse=lambda parent, mode: chosen["value"])
    view.setItemDelegate(drd.DualRenderDelegate(view, components=components))
    view.setModel(model)
    pixels.wait(120)

    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editors = [c for c in view.findChildren(drd.PathField) if c.isVisible()]
    assert len(editors) == 1
    editor = editors[0]

    editor.browse()  # 选中即提交 → 编辑器随即关闭
    pixels.wait(120)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "/tmp/picked.png"
    assert [c for c in view.findChildren(drd.PathField) if c.isVisible()] == []


# ------------------------------------------------------- raw path --
def _raw_path_spec(drd, browse: str):
    return _spec(drd, drd.KIND_RAW_PATH, browse=browse,
                 resolved="/home/user/.cache/albuswall/thumbs")


def test_raw_path_browses_a_directory_when_asked_for_dirs(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """``browse="dir"``：同一个组件，点开的是**目录**对话框（回调拿到 mode）。"""
    asked: list[str] = []
    components = drd.default_components(
        browse=lambda parent, mode: asked.append(mode) or "/tmp/picked")

    spec = _raw_path_spec(drd, drd.BROWSE_DIR)
    view, model = make_view((_caption(drd), spec), {"f": "${path:cache}/thumbs"})
    view.setItemDelegate(drd.DualRenderDelegate(view, components=components))
    view.setModel(model)
    pixels.wait(120)

    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.RawPathField) if c.isVisible()][0]

    assert editor.mode == drd.BROWSE_DIR
    editor.browse()
    pixels.wait(120)

    assert asked == [drd.BROWSE_DIR]
    assert model.index(0, 0).data(drd.DataRole)["f"] == "/tmp/picked"


def test_raw_path_browses_a_file_when_asked_for_files(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """``browse="file"``：同一个组件的另一档，回调拿到的 mode 跟着变。"""
    asked: list[str] = []
    components = drd.default_components(
        browse=lambda parent, mode: asked.append(mode) or "log_config.ini")

    spec = _raw_path_spec(drd, drd.BROWSE_FILE)
    view, model = make_view((_caption(drd), spec), {"f": "${files:log}"})
    view.setItemDelegate(drd.DualRenderDelegate(view, components=components))
    view.setModel(model)
    pixels.wait(120)

    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.RawPathField) if c.isVisible()][0]

    assert editor.mode == drd.BROWSE_FILE
    editor.browse()
    pixels.wait(120)

    assert asked == [drd.BROWSE_FILE]
    assert model.index(0, 0).data(drd.DataRole)["f"] == "log_config.ini"


def test_raw_path_shows_the_raw_text_and_can_preview_the_resolved_one(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """格子里是**原文**；「⇄」把同一个输入框切到解析结果（只读），提交的仍是原文。"""
    spec = _raw_path_spec(drd, drd.BROWSE_DIR)
    raw = "${path:cache}/thumbs"
    view, model = make_view((_caption(drd), spec), {"f": raw})
    pixels.wait(120)

    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.RawPathField) if c.isVisible()][0]

    assert editor.edit.text() == raw            # 平时是原文
    assert editor.edit.isReadOnly() is False

    editor.toggle()                             # ⇄ 看解析结果
    assert editor.edit.text() == "/home/user/.cache/albuswall/thumbs"
    assert editor.edit.isReadOnly() is True
    assert editor.button.isEnabled() is False   # 预览态没有可编辑的东西
    assert editor.text() == raw                 # 但值仍是原文

    editor.toggle()                             # ⇄ 回到原文
    assert editor.edit.text() == raw
    assert editor.edit.isReadOnly() is False

    # 直接敲字：输入框是唯一的编辑面，写回的就是敲进去的原文
    editor.edit.setText("${path:data}/thumbs")
    editor.edit.editingFinished.emit()
    pixels.wait(120)
    assert model.index(0, 0).data(drd.DataRole)["f"] == "${path:data}/thumbs"


def test_raw_path_without_a_resolved_text_cannot_preview(
    qapp, drd
) -> None:
    """没有解析结果（原文 == 解析后）时「⇄」是灰的：按下去什么都不会发生。"""
    component = drd.default_components()[drd.KIND_RAW_PATH]
    field = drd.RawPathField()
    try:
        component.write_widget(
            field, "/tmp/x", drd.GridSpec("f", 0, 0, 9, 1, drd.KIND_RAW_PATH))
        assert field.swap.isEnabled() is False
        field.toggle()
        assert field.edit.text() == "/tmp/x"
    finally:
        field.deleteLater()
        component.widget.deleteLater()


# ---------------------------------------------------------- separator --
def test_separator_is_decorative(make_view, click, spec_rect, pixels, drd) -> None:
    sep = drd.GridSpec("", 0, 0, 12, 1, drd.KIND_SEPARATOR)
    view, model = make_view(
        (drd.GridSpec("f", 0, 0, 6, 1, drd.KIND_INPUT), sep), {"f": "x"}
    )
    index = model.index(0, 0)
    rect = spec_rect(view, index, sep)
    delegate = view.render_delegate
    assert delegate.hit_test(view.visualRect(index), index, rect.center()) is None
    assert delegate.click_action(sep) == "none"
    assert pixels.ink(pixels.grab(view), rect) > 0  # 但确实画了一条线

    click(view.viewport(), rect.center())
    assert delegate.edit_spec is None


# ------------------------------------------------- 每种子部件都画得出 --
@pytest.mark.parametrize("kind", [
    "label", "input", "password", "multiline", "number", "slider",
    "combo", "candidate", "radio", "check", "color", "path", "raw_path",
    "keyseq", "separator",
])
def test_every_kind_paints_ink(make_view, pixels, drd, kind: str) -> None:
    """注册表里有、格子里看不见 —— 那是比崩溃更难查的 bug。

    ``slot`` 不在表里，而且它是**故意**什么都不画的：那一格留给视图摆的真控件
    （见 ``test_dual_render_slot.py`` 里"空地是真的空"那条）。
    """
    spec = drd.GridSpec("f", 0, 0, 12, 1, kind, text="文案", options=("一", "二"))
    data = {
        "f": "示例文本",
        "on": True,
    }
    view, model = make_view((spec,), data)
    cell = view.visualRect(model.index(0, 0))
    rect = view.render_delegate.spec_rect(cell, spec, 1)
    assert pixels.ink(pixels.grab(view), rect) > 0, f"{kind} 在格子里什么都没画"


def test_choose_path_clamps_to_the_file_name_when_asked_to(
    qapp, drd, monkeypatch
) -> None:
    """``browse="name"``：同一支文件对话框，但落进原文的只有文件名。

    值是"一个名字"（``log_config.ini``）时，选完写成绝对路径会让
    ``${path:config}/${files:log}`` 这种模板拼错 —— 所以这一档只留 ``Path(...).name``。
    """
    from PySide6.QtWidgets import QFileDialog

    monkeypatch.setattr(
        QFileDialog, "getOpenFileName",
        staticmethod(lambda parent, caption: ("/home/user/other/log_config.ini", "")))

    assert drd.choose_path(None, drd.BROWSE_NAME) == "log_config.ini"
    assert drd.choose_path(None, drd.BROWSE_FILE) == (
        "/home/user/other/log_config.ini")


def test_clicking_the_toggle_does_not_close_the_editor(
    qapp, drd, make_view, click, spec_rect, pixels
) -> None:
    """「⇄」是编辑器**里面**的一个按钮：它不能把焦点从输入框抢走。

    抢走的后果是 ``QLineEdit.editingFinished`` → 提交 → 委托关掉编辑器，于是"按了
    ⇄ 却什么都没变"（切完就关，格子回到原文）。所以编辑器里的功能按钮一律
    ``NoFocus``。
    """
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    spec = _raw_path_spec(drd, drd.BROWSE_DIR)
    raw = "${path:cache}/thumbs"
    view, model = make_view((_caption(drd), spec), {"f": raw})
    index = model.index(0, 0)
    click(view.viewport(), spec_rect(view, index, spec).center())
    pixels.wait(120)
    editor = [c for c in view.findChildren(drd.RawPathField) if c.isVisible()][0]

    assert editor.swap.focusPolicy() == Qt.NoFocus
    QTest.mouseClick(editor.swap, Qt.LeftButton, pos=editor.swap.rect().center())
    pixels.wait(150)

    alive = [c for c in view.findChildren(drd.RawPathField) if c.isVisible()]
    assert alive, "点了 ⇄ 编辑器就没了 —— 按钮把焦点抢走了"
    assert alive[0].edit.text() == "/home/user/.cache/albuswall/thumbs"
    assert model.index(0, 0).data(drd.DataRole)["f"] == raw     # 值仍是原文
