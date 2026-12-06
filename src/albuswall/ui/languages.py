#
"""界面语言的**纯数据**注册表（不依赖 Qt / 不依赖 GUI 实现）。

放在 ``albuswall.ui`` 根下而不是 UI 实现里，是因为它必须能被「不保证
PySide6 已安装」的代码使用 —— 例如设置页需要语言候选值、配置器要校验
``[ui] language`` 的取值、翻译补充表（:mod:`albuswall.ui.i18n_keys`）要按语言
代码取表。真正的翻译器管理（``QTranslator``）在 ``albuswall.ui.i18n`` 里
（:class:`~albuswall.ui.i18n.TranslationManager` 与 ``set_language`` 接口），
只由 GUI 侧导入。

新增语言需要三样东西，缺一不可：

1. 这里加一行 :class:`Language`（候选值 / 展示名 / 规范化立刻跟上）；
2. ``resources/i18n/albuswall_<code>.ts`` + 编好的 ``.qm``（:meth:`tr` 源文）；
3. ``resources/i18n/keys_<code>``（没有就留空段）里的**纯 key** 补充译文
   （动态文案，见 :mod:`albuswall.ui.i18n_keys`）—— 也就是
   ``resources/i18n/keys.ini`` 里加一段 ``[<code>]``。

设置页的候选值（:func:`language_choices`）和界面上的展示名
（:func:`language_label`）都会自动跟上。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "DEFAULT_LANGUAGE",
    "LANGUAGES",
    "Language",
    "language_choices",
    "language_label",
    "normalize_language",
]

#: 默认界面语言：英文（``.ts`` 源文就是英文，没有译文时界面仍是成品）。
#: 同时也是「没有可用翻译 / 没有配置」时的回落语言。
DEFAULT_LANGUAGE = "en_US"


@dataclass(frozen=True, slots=True)
class Language:
    """一个可选语言。

    ``native_name`` 用**该语言自己的写法**（English / 简体中文 / 日本語），
    因此在任何界面语言下都不需要再翻译一次。
    """

    code: str
    native_name: str


#: 界面语言候选（顺序即设置页下拉框顺序）。
#:
#: 顺序有意义：`ui.setting.kinds` 按**候选数量**选控件（两个 = 两态勾选框，
#: 三个以上 = 下拉），所以"再加一门语言"在界面上是"勾选框变成下拉"。
LANGUAGES: tuple[Language, ...] = (
    Language("zh_CN", "简体中文"),
    Language("en_US", "English"),
    Language("ja_JP", "日本語"),
)

_LANGUAGE_BY_CODE: dict[str, Language] = {
    language.code: language for language in LANGUAGES
}

#: 全部可选语言代码，顺序同 :data:`LANGUAGES`。
LANGUAGE_CODES: tuple[str, ...] = tuple(
    language.code for language in LANGUAGES)


def language_choices() -> tuple[str, ...]:
    """设置页下拉框的候选值（语言代码）。"""
    return LANGUAGE_CODES


def language_label(code: object) -> str:
    """语言代码 → 展示名；未知代码原样返回，方便排查配置。"""
    text = str(code or "").strip()
    if not text:
        return ""
    language = _LANGUAGE_BY_CODE.get(text)
    return language.native_name if language is not None else text


def normalize_language(language: object) -> str | None:
    """把外部给的字面量规范成 ``zh_CN`` / ``en_US`` 这样的语言代码。

    接受这些写法（大小写 / 短横线 / 母语名都无所谓）：

    * 规范代码：``"zh_CN"``、``"en_US"``
    * 短横线 / 大小写变体：``"zh-CN"``、``"EN_us"``
    * 语言前缀（唯一时）：``"zh"``、``"en"``、``"ja"``
    * 母语名：``"简体中文"``、``"English"``、``"日本語"``

    未知写法返回 ``None``。

    住在**纯数据**这一层（而不是 ``albuswall.ui.i18n``）：配置器校验一个取值、
    翻译补充表按语言代码取表，都不该为此 import Qt。
    """
    text = str(language or "").strip()
    if not text:
        return None

    # 1) 精确命中
    if text in LANGUAGE_CODES:
        return text

    # 2) 短横线 / 大小写变体
    folded = text.replace("-", "_").casefold()
    for code in LANGUAGE_CODES:
        if code.casefold() == folded:
            return code

    # 3) 母语名（设置页显示的就是它）
    for code, name in (
        (language.code, language.native_name) for language in LANGUAGES
    ):
        if name.casefold() == text.casefold():
            return code

    # 4) 语言前缀（存在多个同前缀语言时不猜）
    matches = [code for code in LANGUAGE_CODES
               if code.split("_")[0].casefold() == folded]
    return matches[0] if len(matches) == 1 else None
