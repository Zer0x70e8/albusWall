# resources/i18n

界面文案的翻译资源。**两条通道**，缺一不可：

| 通道 | 文件 | 管什么 | 谁读它 |
| --- | --- | --- | --- |
| Qt 翻译器 | `albuswall_<code>.ts` / `.qm` | 源码里的**字面量** `tr("...")` | `QTranslator`（`albuswall/ui/i18n.py`） |
| 纯 key 补充表 | `keys.ini` | 源码里的**动态文案**（数据表里的段标题 / 设置项名与说明 / 字段标签 / 状态字） | `albuswall/ui/i18n_keys.py` |

```
albuswall_en_US.ts   albuswall_en_US.qm     # 源码语言：.ts 是模板，.qm 是空的
albuswall_zh_CN.ts   albuswall_zh_CN.qm
albuswall_ja_JP.ts   albuswall_ja_JP.qm
keys.ini                                     # [en_US] / [zh_CN] / [ja_JP] 三段
README.md
```

## 为什么要两条通道

`pyside6-lupdate` 只提取**字面量** `tr("...")`。而这几类文案在源码里是**数据表里
的字符串**，`self.tr(SECTION_TITLES[key])` 这种写法抓不到 —— 于是它们在**任何**
语言的 `.qm` 里都不存在，界面会一直显示源文（设置页过去就是这样）：

* 设置页的分段标题（`ui/setting/entries.py` 的 `SECTION_TITLES`）；
* 设置页每一行的**名字与说明**（`SETTING_LABELS` / `SETTING_DESCRIPTIONS`，
  同一模块）—— 配置声明里只有类型 + 默认值，这两样只能由表给；
* 设置页右侧的状态字（`unsaved` / `default`，`ui/setting/rows.py`）；
* 信息面板的字段标签（`ui/model/metadata_model.py` 的 `DEFAULT_FIELD_SPECS`）。

所以这些走 `keys.ini`：**key 是稳定的纯标识**（`section.ui`、`setting.ui.theme`、
`meta.unsaved`、`metadata.file_size`），与源文怎么写无关 —— 改一句源文不会让译文
失效。缺段 / 缺 key / 缺文件都只是**回退源文**，永远不会是空字符串。

设置项的名字 / 说明用的是 `setting.<点号名>` 与 `setting.<点号名>.desc` 两组 key：
表里**没登记**的那条设置不查这张表（界面直接显示它的键名），所以不必"覆盖全部
设置项"；登记了新的一条就要在三种语言里各补两行，否则 `--check` 会报缺键。

## 约定

* `tr("...")` 的**源文统一英文**；少数动态数据（信息面板的字段标签）源文是中文，
  它们的译文在 `keys.ini` 里；
* `en_US` 是**源码语言**：`.ts` 里全部条目都是未译（`lrelease` 会忽略它们），界面
  直接显示源码里的英文 —— 这是正常的，不是漏译；
* `zh_CN` / `ja_JP` 必须 **0 条 unfinished**，否则那些字符串显示英文；
* 新增文案时写**英文源文**，然后跑一次生成脚本（见下）。

## 生成（不要手改 `.qm`）

```bash
python scripts/build_i18n.py              # 重提取全部 .ts + 重编译全部 .qm
python scripts/build_i18n.py --no-extract # 只重编译（.ts 刚手改过）
python scripts/build_i18n.py --check      # CI：.ts 是否落后于源码 / 有未译 / keys 缺键
python scripts/build_i18n.py --new ko_KR  # 新建一门语言（.ts 骨架 + 尝试编译）
```

`.ts` 是**可编辑源**（`pyside6-linguist` 打开，或让 AI 按源文整份翻译），`.qm` 是
**生成物**（`pyside6-lrelease` 编译）。源码改了文案之后不跑这一步，`.qm` 就与代码
脱节：界面静默退回源文。

## 加一门语言

三处都要改，缺一不可：

1. `albuswall/ui/languages.py` 的 `LANGUAGES` 加一行 `Language("ko_KR", "한국어")`
   —— 设置页的候选值、`normalize_language`、展示名立刻跟上；
   （候选数只影响控件形状：两个候选时 `ui.language` 是两态勾选框，三个以上是
   下拉，见 `ui/setting/kinds.py` 的产品规则。）
2. 跑 `python scripts/build_i18n.py --new ko_KR` 生成 `.ts`，补完译文后
   `python scripts/build_i18n.py --no-extract` 编出 `.qm`；
3. `keys.ini` 加一段 `[ko_KR]`，以 `[en_US]` 段的 key 集合为准填译文（缺的键回退
   源文，不会炸）。

## 运行期切换

```python
from albuswall.ui import set_language          # 模块级，最省事
set_language("en_US")                          # 也接受 "en" / "en-US" / "English"
set_language("zh_CN")                          # 也接受 "zh" / "zh-CN" / "简体中文"
set_language("ja_JP")                          # 也接受 "ja" / "ja-JP" / "日本語"

app.set_language("ja_JP")                      # albuswall.ui.Application 实例
container.get("i18n").set_language("ja_JP")    # 依赖容器
```

未知写法返回 `False`（当前语言不变）。启动语言取自配置 `[ui] language`
（`albuswall.ui.bootstrap.UIConf`），候选就是 `languages.LANGUAGES`。

`TranslationManager.set_language` 会顺手把语言代码推给 `i18n_keys`
（`i18n_keys.set_language`），所以 `.qm` 与 `keys.ini` 两条通道永远同步。

切换后控件在事件循环下一轮刷新（Qt 广播的是 post 事件），所以调用后不要立刻断言
界面文字 —— `app.processEvents()` 之后再看。
