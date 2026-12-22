# 资产类型：一处定义，一处决定，各处执行

> 面向：改到"这是个什么文件""这条资产怎么显示"的人。
>
> 一句话结论：**格式的定义在 `common/media`，格式的处置决定在
> `service/media`，其余各层只消费 `MediaPlan`**。写新后缀的地方只有一个。

---

## 一、改之前是什么样（以及为什么必须收）

同一个问题（"这是个什么东西"）有六处各写一份答案，而且互不一致：

| 位置 | 当时的做法 | 它与别人的分歧 |
| --- | --- | --- |
| `repositories/utils/exif.py` | `SUPPORTED_IMAGE_EXT` / `SUPPORTED_VIDEO_EXT` 两个手写集合 | `.heic` / `.avif` 不在这里，但在 UI 候选里 |
| `service/importer/processing.py` | 一张 20 行的魔数表 | `.tif` 只在 UI 有；exif 写的是 `.tiff` |
| `ui/window/source/detail_widget.py` | 下拉候选 `_DEFAULT_SUFFIXES` 手写 14 个后缀 | 视频 / 图片混着列，成员与上面两张表都不一样 |
| `ui/delegate/trash_album_delegate.py` | `ICON_SUFFIXES`（含 `.svg` / `.ico`） | 这两个后缀别处都不算"资产" |
| `service/source/runtime/scanning.py` | `file_types` 的 glob 归一 | 与导入规则的归一各写一遍 |
| `service/importer/rules.py` | 后缀条件归一（`"jpg"` → `".jpg"`） | 同上，第三份归一 |

而"是不是图片"是各处现场拼字符串：

* 缩略图链路（`service/thumbnail/renderer.py`）：**不判断**，直接交给 Pillow
  试。视频 / PDF 要炸一次 `UnidentifiedImageError` 才知道，而那个异常和
  "JPEG 损坏"是同一个异常 —— 日志里分不出"不支持"和"坏了"，排查方向正好相反；
* 界面预览（`ui/presenter/viewer_presenter.py` → `ImageLoader`）：同样不判断，
  交给 `QImageReader` 试，失败后视图一片空白；
* 导入链路（`processing.py`）：`mime_type.startswith("image/")` 决定读不读 EXIF，
  于是 Pillow 根本读不了的 SVG / HEIC 也白跑一趟。

结果就是：**一条视频在导入路径上认得出来，在缩略图路径上要炸一次，在界面上
是一片空白**，而三处各自都"有道理"。

---

## 二、现在的四层

```
common/media/formats.py     MediaKind（大类） + AssetFormat（根枚举，无成员）
                            + ImageFormat / VideoFormat / AudioFormat /
                              DocumentFormat / UnknownFormat（派生子枚举）
                            + FormatSpec（后缀 + 能力）  ← 唯一的能力声明处
common/media/magic.py       MagicRule 表：按**文件头**判断，不靠后缀
service/media/service.py    MediaPlan + MediaTypeService（"怎么办"）
各消费方                    缩略图 / 界面 / 导入 / 界面候选
```

### 2.1 枚举：格式是基本单位

* **根枚举** `AssetFormat` 自己不持有成员，所以可以被继承；派生子枚举的成员
  `isinstance(x, AssetFormat)` 为真，行为（`.kind` / `.suffixes` /
  `.can_thumbnail` / `.can_preview`）在基类实现一次。
* **成员的字符串值 = 规范 MIME**。这不是巧合而是契约：`assets.mime_type`
  那个字符串字段就是它，`mimetypes.guess_type()` 的返回值也能直接查表。
* **大类型** `MediaKind`（`image` / `video` / `audio` / `document` / `unknown`）
  是判行为时的粒度（占位图标、分组），不承担能力判断。

### 2.2 能力按**格式**声明，不按大类拍脑袋

`FormatSpec` 有两条独立的旗标，因为它们由**两套不同的解码器**实现：

| 旗标 | 含义 | 实现方 |
| --- | --- | --- |
| `thumbnail` | 能不能出缩略图 | `utils/image` → Pillow |
| `preview` | 能不能在界面上按图显示 | `QImageReader`（Qt imageformats） |

两者不重合，而且这是有意义的：

* `PSD` —— Pillow 能读合成图，Qt 读不了 → `thumbnail=True, preview=False`；
* `SVG` —— Qt 装插件能画，Pillow 完全不能 → `preview=True, thumbnail=False`；
* `HEIC` / `AVIF` —— 两边都不行 → 两个都 `False`（识别出来只为给出明确的"不支持"）。

"没说能就是不能"：默认两个 `False`，新格式必须显式声明。

### 2.3 按内容判断：魔数优先，后缀只是兜底

`common/media/magic.py` 的表是一行 `(偏移, 签名, 格式)`，带两种可选条件：

* `mask` —— 只比对稳定位。MP3 帧头 `0xFFE0` 掩码屏蔽版本 / 层 / 保护位，
  这就是"**任意版本**"的写法；
* `needle` —— 同一魔数对应多个格式时用子串区分（EBML 是 `.mkv` 还是 `.webm`
  看 `DocType`）。

表**顺序即优先级**（`ftypheic` 必须排在笼统的 `ftyp` 之前，弱签名 `BM` 放最后）。
MIME 不带版本号，所以只比对稳定的魔数位，绝不比对版本 / 长度字段。

于是"后缀写着 `.png`、内容其实是 MP4"的文件会被认成 MP4，而不是被送进
Pillow 换成一句"渲染失败"。

### 2.4 处置计划：一处决定，多处执行

```python
plan = media.plan_for_asset(asset)   # mime_type 优先，后缀兜底
plan.kind            # MediaKind
plan.format          # AssetFormat（认不出就是 UnknownFormat.UNKNOWN）
plan.mime            # 可直接写 assets.mime_type
plan.can_thumbnail   # 缩略图链路用
plan.can_preview     # 界面用
plan.placeholder     # 界面占位键："image" / "video" / "audio" / "document" / "unknown"
```

服务是**无状态纯函数 + 一个薄壳**（`MediaTypeService` 只多一层 MIME 缓存），
所以同样的输入在界面线程、服务层、导入的进程池里得到同样的回答。这也是它
必须**不 import Qt** 的原因 —— Qt 被限制在 UI 层。

边界（硬要求）：

* 本层**不做**文件处理：不读图、不抽帧、不解码、不写盘；
* 本层**不认识 DTO**：`plan_for_asset` 按鸭子类型取 `mime_type` / `file_path`，
  传 dict 也行。

---

## 三、落地到各处（改到哪儿看哪儿）

| 消费方 | 用它做什么 |
| --- | --- |
| `service/thumbnail/renderer.py` | `plan_for_file(src)`（读文件头）；`can_thumbnail` 为假 → 抛 `UnsupportedMediaError`，**不把文件交给 Pillow 试**。这是永久失败（`is_permanent_render_error`），与"图片损坏"分开 |
| `service/importer/processing.py` | `detect_magic` 只是 `read_head + match_mime` 的薄封装；EXIF 门控用 `plan_for_mime(...).can_thumbnail` 取代 `startswith("image/")` |
| `ui/presenter/viewer_presenter.py` | 打开详情先问计划：`can_preview` 为假就**不发起加载**，让详情页画占位（`Detail.set_media_placeholder`）；预取邻居同理（`plan_for_path`，零 IO）。占位的**外观**从 `[ui]` 读（`ui/presenter/media_placeholder.py`），判定仍归这里 |
| `ui/presenter/content_presenter.py` | 每行把 `MediaKind` 写进模型（`ItemRole.MediaKind`）；`can_thumbnail` 为假就**不排缩略图任务** |
| `ui/delegate/asset_thumb_delegate.py` | 无图的格子按 `ItemRole.MediaKind` 画一行短标签（`VIDEO` / `AUDIO` / `DOC` / `IMG` / `?`）。委托不认识服务，也不判断格式 |
| `ui/widgets/view/media_viewer.py` | `paintEvent` 在没有 pixmap 且有占位时画标签 + MIME；`set_pixmap` 收到真图自动撤占位 |
| `ui/window/source/detail_widget.py` | 后缀下拉候选 = `suffixes_of(IMAGE, VIDEO, AUDIO, DOCUMENT)` |
| `ui/delegate/trash_album_delegate.py` | 图标后缀 = `can_preview` 的图片格式后缀 |
| `repositories/utils/exif.py` | `SUPPORTED_IMAGE_EXT` = `can_thumbnail` 的图片后缀；`SUPPORTED_VIDEO_EXT` = 视频后缀 |

`MediaPlan` 是**真值恒为真**的（`__bool__` 返回 `True`）：`if plan:` 不能被误读成
"能缩略"，能力一律用 `plan.can_thumbnail` / `plan.can_preview` 查。

---

## 四、新增一个格式（三步）

1. 在 `common/media/formats.py` 的对应子枚举里加一行：`WEBP = "image/webp"`；
2. 在同一文件的 `_FORMAT_SPECS` 里加一行：`ImageFormat.WEBP: FormatSpec((".webp",), thumbnail=True, preview=True)`；
3. 在 `common/media/magic.py` 的 `MAGIC_RULES` 里加一条签名（注意"先具体后笼统"）。

漏了第 2 步会在 **import 期**直接炸（`_build_indexes` 的双向校验），不会变成
"运行时某张图突然没缩略图"；同一个后缀指向两个格式同样是 import 期错误。

界面侧不需要改：占位标签按大类型取（`ui/utils/media_placeholder.py`），
下拉候选与图标后缀都是从规格表派生的。

---

## 四之二、占位的外观是配置，判定不是

"没有预览"时画什么由两条 ``[ui]`` 设置决定（**配置器**，住在 `ui.ini`）：

| 键 | 默认值 | 含义 |
| --- | --- | --- |
| `unsupported_media_icon` | `${path:icons}/${files:unsupported_media_icon}` → 随包 `unsupported_media_icon.svg`（一个哭脸的媒体文件） | 图标。**留空 = 不要图标**（这与其它图标的语义不同：那些留空时主题链还会去图标目录找同名文件） |
| `unsupported_media_text` | `{kind}` | 文案模板，`{kind}` 换成大类名。留空 = 不画文案 |

两条都留空 = 完全关掉占位（回到改造前的一片空白）。图标走与收藏爱心、库视图
图标**同一条主题链**（用户主题 → 当前主题 `icons/` → 随包 `default` 主题），
所以换主题时占位图跟着换。

链路：

```
ui.ini  [ui] unsupported_media_icon / _text
  └─ ui/presenter/media_placeholder.py   placeholder_style(theme) → PlaceholderStyle(icon, text)
       ├─ ContentPresenter  → delegate.set_placeholder_style(...)   （网格：图标在上、文案在下）
       └─ ViewerPresenter   → Detail.set_media_placeholder_style(...) → MediaViewer（大图：图标 + 文案 + MIME）
```

视图只接 `PlaceholderStyle` 这个**不可变值**（`ui/utils/media_placeholder.py`），
不读配置、不认识服务 —— 与 `ui/model/roles.py` 的分层约定一致。

**"能不能预览"不在这两条设置里**，而且必须是：改配置不会让一条视频变成能预览。
另一条硬约束是**只有"类型不支持"才画占位** —— 缩略图还没好、源离线、文件不在
这些"只是现在没有图"的情况保持空白（`ItemRole.MediaKind` 为 `None` /
`MediaViewer._placeholder` 为 `None`），否则用户会以为图片丢了。

## 五、未知格式是一种结论，不是异常

认不出的格式得到 `kind=UNKNOWN` / `format=UnknownFormat.UNKNOWN` /
`mime=application/octet-stream`（正是 `MAGIC_LAX` 的降级值，所以库里存
`octet-stream` 与枚举里的 `UNKNOWN` 天然对齐），两种能力都是 `False`，
占位是 `unknown`。

调用方据此画占位、跳过渲染，**不要**再自己去试解码器 —— 试的结果早就知道了。

`image/x-canon-cr2` 这类"顶层域说得清、格式没收录"的 MIME 会得到
`kind=IMAGE`（占位按图片画）+ 两种能力全 `False`（我们确实不会处理它）。
要区分"认识"与"属于哪一类"：看 `plan.is_known` 和 `plan.kind`，别混用。

---

## 六、这轮没动的（下一轮的候选）

1. **后缀归一仍有三份**：`service/source/runtime/scanning.py` 的 glob 归一
   （`"jpg" / ".jpg" / "*.jpg"` → `"*.jpg"`）、`service/importer/rules.py`
   的规则后缀归一、`dto/source/query.py` 的 `get_allowed_extensions`。
   它们语义相近但不完全等同（glob 与"后缀集合"），值得单独一轮收敛到
   `common/media` 旁边。
2. ~~**相簿封面**~~ —— **视频封面已修**（见第七节）：封面能按图预览就用原图，
   否则（视频）换成它那张缩略图。`AlbumModel` 仍然没有 `MediaKind` 那条 role，
   所以"视频封面**还没生成帧**"时那一格是空白而不是占位 —— 这是剩下的半个口子。
3. **`assets.mime_type` 没有第二列**。要不要落一个 `asset_kind` 列？目前
   不需要（判定是纯函数、无 IO，`plan_for_mime(asset.mime_type)` 就够了），
   但如果将来要在 SQL 里按"只显示图片"过滤，就得把这个结论落库或落进谓词。
4. ~~**视频缩略图**~~ —— **已做**（见第七节）。

---

## 七、视频缩略图（已接上，与上面四节同一套口径）

视频从"只识别"变成了"能缩略"。改动面与当初预判的一致：**规格表一个旗标 +
渲染器一个分支**，其余各层不需要知道多了这件事。

```
common/media/formats.py    VideoFormat.* 的 FormatSpec 加 thumbnail=True
                           （preview 仍是 False：QImageReader 读不了容器格式）
utils/video.py             ffmpeg 抽一帧 → PIL.Image（stdout 管道，不落临时文件）
service/thumbnail/renderer.py
                           base_image(plan, src)：图片走 Pillow、视频走 ffmpeg；
                           抽帧时长边压到最大 spec，4K 源不会整张解码进内存
```

**依赖是可选的**：`ffmpeg` 依次从 `ALBUSWALL_FFMPEG` → PATH →
`imageio-ffmpeg`（自带的二进制，已放进 `[ui]` / `[all]` extra）里找。三处都没有
时抛 `FfmpegUnavailable` —— 那是**环境**问题，走**可重试**路径；抽不出帧才是
`VideoFrameError`（永久失败）。这个区分是硬要求：把"没装工具"也写成永久失败，
一台没装 ffmpeg 的机器会把整库视频一次烧成"永远失败"，装上工具也不会重跑。

**代次迁移**：永久失败标记是跨进程的，上一版对视频写下过 `fail/<md5>.png`，
不清掉的话这一版升级了也不出图。`ThumbnailService.start()` 会拿
`renderer.RENDER_GENERATION` 跟 `<root>/.render-generation` 比，不一致就清一次
`fail/` 并写新代次。**以后渲染能力再变，把 `RENDER_GENERATION` 加一即可。**

界面侧只动了两处：

* `ContentPresenter._wants_placeholder(plan)` —— `can_thumbnail` 为假**或**
  `kind is VIDEO` 时给占位：视频那一帧是异步来的，期间先画 `VIDEO`，帧到了换成
  真图（能缩略的图片仍然保持"空白 = 还没好"）；
* `AssetThumbDelegate._draw_video_badge` —— 视频**有**缩略图时正中盖一枚播放
  三角（抽出来的一帧静图和照片长得一样，需要角标区分）；没有缩略图时不盖，
  那一格已经有占位了。

详情页"大图"（后续补上）：`can_preview` 对视频仍然是 `False` —— 它的定义就是
"`QImageReader` 解得开"，这个事实不变。真正接上的是**抽帧那条路**：

```
utils/video.py                        ffmpeg 抽一帧
ui/widgets/widget/image_loader.py     load_full(path, token, video_frame=True)
                                      → worker 里抽帧 → QImage（不碰 QPixmap）
ui/presenter/viewer_presenter.py      _preview_source(plan) 三分：
                                        can_preview              → 原图
                                        kind=video 且 has_ffmpeg → 抽一帧
                                        其余                     → 占位
```

### 播放（QtMultimedia）

视频现在**能播**（不是只显示一帧）：

```
ui/widgets/view/media_viewer.py    play_video(path) → QMediaPlayer + QAudioOutput + QVideoSink
                                   videoFrameChanged → QImage → paintEvent 按图片同一套几何画
ui/presenter/viewer_presenter.py    _preview_source(plan) 优先级：
                                       can_preview          → 原图
                                       video + QtMultimedia → 播放（PREVIEW_PLAY）
                                       video + 只有 ffmpeg  → 抽一帧（PREVIEW_FRAME）
                                       其余                  → 占位
ui/window/detail.py                detail.play（键 P）/ 点画面 = 播放暂停
```

为什么不 `QVideoWidget`：那是个**接管整块画面**的独立控件，铺上去之后自绘的
缩放 / 平移 / 占位全部失效。走 `QVideoSink` 自己画，视频和图片共用同一套视图
逻辑（缩放、拖动、"至少留 25% 可见"、换资产复位都照旧生效）。

控制条终于接上了（此前是空转）：进度 = `position / duration`，拖进度条 →
`setPosition`，音量 / 静音 → `QAudioOutput`。播放解不开（解码器不认这个编码）时
发 `playback_failed`，presenter 退回去走抽帧那条路。

### 卡顿那次：帧转换不许留在 GUI 线程

日志里那段录屏是 **2560×1600 @ 117.98 fps**，`QVideoSink.videoFrameChanged` 一秒
能送 ~110 帧进来。而 `QVideoFrame::toImage()`（YUV→RGB + 一份 16MB 拷贝）实测
**6.4ms/帧（最坏 14.8ms）** —— 它原来在槽里（= GUI 线程）跑，光这一句就吃掉
**70% 的主线程预算**，滚轮 / 按键 / 重绘全排在它后面（日志里还先失败一次
`CUDA_ERROR_OUT_OF_MEMORY`，所以是纯软件转换）。解码本身在 Qt 的 FFmpeg 线程，
不是瓶颈。

现在的做法（`ui/widgets/view/media_viewer.py`）：

| 手段 | 说明 |
| --- | --- |
| 限流 | `MediaViewer.MAX_FPS = 60`：显示器画不了那么多帧，中间的直接丢 |
| 换线程 | `_VideoFrameTask` 在 1 线程池里做 `toImage()`，GUI 只剩贴图 |
| 背压 | 一次只准一帧在转，期间只留"最新那一帧"，慢了就自动降帧而不是堆积 |
| 邮箱 | worker **不 emit Qt 信号**，写进带锁的 `_frame_mailbox`；GUI 线程 `QTimer` 来取 |
| 不可见不转 | 详情页被盖住 / 切走时一帧都不转（声音照旧） |

GUI 线程占用实测 **75% → 6.7%**（贴图 1.0ms/帧 × 60/s）。

⚠️ **"邮箱 + 定时器"不是审美选择**：最早是 worker 里 `emit` 一个跨线程信号，
  实测**偶发死锁**（PySide 从外部线程 emit、GUI 线程正在跑事件循环时卡住，
  表现是"点一下画面就僵住"，约 5~10 次一遇）。邮箱 + 16ms 定时器没有这个风险。

两个约束值得记住：

* **分层**：`ui/widgets` 不许 import `albuswall.service`（`tests/test_ui/test_layering.py`），
  所以"这条要不要抽帧"是 presenter 算出来的**布尔**，加载器只照做；
* **环境**：判据里带 `has_ffmpeg()`。没有外部工具就不假装能预览 —— 否则会退化成
  "加载失败、一片空白"，不如老实显示占位（一条日志说清是没装工具）。

**导入期的元数据**也跟着通了：`extract_video_metadata`（ffprobe）与
`extract_image_metadata`（Pillow）是**两个入口、同一个四元组契约**
（width / height / taken_at / exif_json）。过去导入侧只有 Pillow 那一个入口，
视频即使被放行也只会白跑一次 Pillow 拿回空结果（库里留着 0×0 的视频行）。
`taken_at` 统一剥掉时区（图片是本地挂钟时间，混用会让排序错）。
