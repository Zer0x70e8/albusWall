#
"""媒体内容视图（``MediaViewer``）：贴图 / 缩放 / 拖动 / 无图占位 / 播放控件。

对外只有四个信号：:attr:`MediaViewer.zoom_changed`（有效缩放比例变了）、
:attr:`MediaViewer.seek_requested`、:attr:`MediaViewer.volume_changed`、
:attr:`MediaViewer.mute_toggled`（后三个是控件条上的用户意图）。视图自己不需要
知道「谁在显示缩放比例」，状态栏 / HUD 之类挂在外面接这个信号即可。

名字的来历
==========

它原本叫 ``ImageViewer`` —— 只能看图。现在它还承担「这类资产没有预览」的占位
（视频 / 音频 / 文档 / 解不开的图片格式）与播放控件条，所以改叫 ``MediaViewer``
（与 ``common/media`` / ``service/media`` / ``ui/utils/media_placeholder`` 同一套
命名）。它**仍然不播放**：解码、抽帧、真正的时间轴都不在这里，它只是「一块能
显示媒体内容、能承载播放控件的画面」。

内容可以移出画面，但留一条底线
==============================

拖动 / 滚轮平移**任何情况下都可用**（图片比视口小也行、适应窗口时也行），过去
``_clamp_offset`` 在「图 <= 视口」时把偏移夹成 0，于是小图与适应窗口状态完全拖
不动。现在的规则是：**内容可以移出画面，但视口里必须还留着
:data:`MediaViewer.MIN_VISIBLE_RATIO` 的可见比例**（宽、高分别算）。

限制的来源不是「不许离开画面」，而是「离开了就再也找不回来」：一旦内容整体滑出
视口，屏幕上什么都没有，用户没有任何手段把它拖回来（只能滚轮缩放回适应窗口）。
留 25% 既给足自由度，又保证永远抓得住。

切换资产会重置视图
==================

:meth:`MediaViewer.set_pixmap` 是**唯一**的换图入口，它同时把缩放与偏移复位
（:meth:`MediaViewer.reset_view`）。过去还有一个 ``replace_pixmap``（保留缩放 /
偏移只换图），那是「换资产后停在上张图的缩放倍率上」的来源之一，已删掉 ——
换资产就是换资产，视图状态不该跨资产存活。

播放控件条
==========

* 进度条：:meth:`MediaViewer.set_progress_bar`。默认在视图底部铺一条内部进度条
  （:class:`~albuswall.ui.widgets.view.media_progress_bar.MediaProgressBar`）；
  也可以把**外部创建的**进度条交进来 —— 语义照抄 Qt 的
  ``QAbstractScrollArea::setHorizontalScrollBar``（所有权交给这层、由这层摆放），
  另外多给一个 ``reparent=False``：进度条被别的层挡住时，让宿主自己把它装在
  别处（例如状态栏那一行），这里只驱动它，不抢它的父子关系；
* 音量条：:class:`~albuswall.ui.widgets.view.media_volume_bar.MediaVolumeBar`，
  定位**锚在进度条的音量按钮上**（鼠标进按钮时出现，进条子时留住，都离开就收起）。
  它不参与布局，是浮在窗口上的一块，所以不会被内容裁掉。

播放视频
========

视频**能播**（不是只显示一帧）：:meth:`MediaViewer.play_video` 把文件交给
QtMultimedia（``QMediaPlayer`` + ``QAudioOutput`` + ``QVideoSink``），解出来的
每一帧经 ``videoFrameChanged`` 变成一张 ``QImage``，再由本控件的 ``paintEvent``
按**和图片完全相同**的缩放 / 平移规则画出去 —— 于是看视频时缩放、拖动、
「内容至少留 25% 可见」这些规则全都照旧生效。

为什么不直接用 ``QVideoWidget``：那是个会**接管整个画面**的独立控件，铺上去
之后本控件自绘的缩放 / 平移 / 占位全部失效（它自己画在上面）。走 ``QVideoSink``
拿帧自己画，是唯一能让视频和图片共用同一套视图逻辑的做法。

**帧转换不许在 GUI 线程做**（这是踩过的坑）
==========================================

解码在 Qt 自己的线程里，但 ``QVideoSink.videoFrameChanged`` 的槽在 **GUI 线程**
执行 —— 一帧 2560×1600 的 ``QVideoFrame::toImage()``（YUV→RGB + 一份 16MB 拷贝）
实测 **6.4ms**（最坏 14.8ms）。一段 120fps 的录屏一秒能送 110 帧进来，光这一句
就把 **70% 的主线程预算**吃光，界面于是卡：滚轮、按键、重绘全部排在它后面。
（日志里能看到源是 ``117.98 fps``，而 hwaccel 还会先失败一次
``CUDA_ERROR_OUT_OF_MEMORY``，所以是纯软件转换。）

现在的做法：

* **限流**（:data:`MediaViewer.MAX_FPS`）—— 显示器画不了那么多帧，中间的直接丢；
* **把转换搬到 worker 线程**（:class:`_VideoFrameTask`，一个 1 线程的池）——
  GUI 线程只剩"贴一张已经转好的 ``QImage``"（实测 1.0ms/帧）；
* **worker 不往 GUI 线程发 Qt 信号**：它只把转好的帧写进一个带锁的**邮箱**
  （:meth:`MediaViewer._put_frame`），GUI 线程用一个 :class:`QTimer` 来取。
  最早是 worker 里 ``emit`` 一个跨线程信号，实测**偶发死锁**（PySide 从外部
  线程 emit、GUI 线程正在跑事件循环时会卡住，表现为"点一下画面就僵住"）——
  邮箱 + 定时器没有这个风险，代价只是多一个 16ms 的定时器；
* **背压**：同一时刻只允许一次转换在飞，期间的新帧只留"最新那一张"
  （``_pending_frame``），转换完立刻接着转最新帧 —— 慢的时候自动降帧而不是堆积；
* **隐藏就不转**：控件不可见（详情页被盖住 / 切走）时一帧都不转。

音频走 ``QAudioOutput``（不用自己解码）：音量条 / 音量按钮推过来的值直接转给
它，进度条推过来的跳转直接转给 ``QMediaPlayer.setPosition``。

外部没有 QtMultimedia（PySide6 装的是 Essentials 而不是 Addons）时
:meth:`MediaViewer.supports_playback` 返回 ``False``，调用方退回去显示抽出来的
那一帧（见 :mod:`albuswall.utils.video`）—— 播不了不等于没有画面。
"""

import math
import threading
import time
from typing import Any

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRunnable,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImage,
    QPainter,
    QPixmap,
    QWheelEvent,
    QNativeGestureEvent,
    QMouseEvent,
    QResizeEvent,
    QPaintEvent,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from albuswall.log import getLogger

from ...utils.media_placeholder import (
    DEFAULT_PLACEHOLDER_STYLE,
    PlaceholderStyle,
)
from .media_progress_bar import MediaProgressBar
from .media_volume_bar import MediaVolumeBar

__all__ = ["MediaViewer"]

logger = getLogger(__name__)

#: 占位文案的颜色（中性灰，亮 / 暗主题下都读得清）。
PLACEHOLDER_COLOR = QColor(140, 140, 140)
#: 附加说明（MIME）的颜色：比主标签更淡一档。
PLACEHOLDER_DETAIL_COLOR = QColor(140, 140, 140, 170)
#: 主标签字号 = 视口短边 × 这个比例（大窗口不至于变成一个点）。
PLACEHOLDER_TEXT_RATIO = 0.055
#: 附加说明字号 = 主标签 × 这个比例。
PLACEHOLDER_DETAIL_RATIO = 0.55
#: 占位图标边长 = 视口短边 × 这个比例（比文案大，是这一屏的主角）。
PLACEHOLDER_ICON_RATIO = 0.2

#: 内部进度条距视图左右 / 底边的留白。
CONTROL_MARGIN = 12
#: 音量条与音量按钮之间的间距。
VOLUME_BAR_GAP = 6
#: 拖动的"算点击"阈值（像素）：指针移动没超过它，按下 + 抬起就当一次点击
#: （视频上一按 = 播放 / 暂停），超过就是拖动（平移画面）。
CLICK_SLOP = 4


class _VideoFrameTask(QRunnable):
    """worker 线程：``QVideoFrame`` → ``QImage``（软件帧，纯 CPU 转换）。

    为什么要单独一个 runnable：见模块文档「帧转换不许在 GUI 线程做」。
    这里只做一件事 —— 转换，然后把结果写进**邮箱**（一个带锁的槽位）。
    **不 emit 任何 Qt 信号**：从外部线程 emit 到 GUI 对象上会偶发死锁（踩过），
    而写一个 Python 属性 + 让 GUI 线程的定时器来取没有这个问题。

    只对 ``HandleType.NoHandle``（软件帧）用这条路：硬件帧的转换要碰 RHI /
    解码器的上下文，跨线程映射不安全，那种情况仍在 GUI 线程就地转换。
    """

    __slots__ = ("_frame", "_put", "_generation")

    def __init__(self, frame: Any, put: Any, generation: int) -> None:
        super().__init__()
        self._frame = frame
        #: 线程安全的投递口（``MediaViewer._put_frame``）：``put(image, gen)``
        self._put = put
        self._generation = generation
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            image = self._frame.toImage()
        except Exception:  # noqa: BLE001 - 坏帧不该掀掉 worker 线程
            image = QImage()
        try:
            self._put(image, self._generation)
        except Exception:  # noqa: BLE001 - 控件已销毁：静默丢掉这一帧
            pass


class MediaViewer(QWidget):
    """媒体视图：缩放 + 四向平移 + 无图占位 + 进度条 / 音量条（作为 Detail 的子控件存在）。"""

    #: 有效缩放比例（``_fit_scale() * _scale``）变化时发出；载荷是比例值。
    zoom_changed = Signal(float)
    #: 用户在进度条上要求跳到某个位置（``0.0``–``1.0``）。
    seek_requested = Signal(float)
    #: 用户要求改音量（``0.0``–``1.0``）。
    volume_changed = Signal(float)
    #: 用户按了音量按钮（``True`` = 静音）。
    mute_toggled = Signal(bool)
    #: 播放状态变了（``True`` = 正在播）。播放 / 暂停的按钮与状态栏挂这条。
    playback_state_changed = Signal(bool)
    #: 这个文件解不开（没有解码器 / 文件坏了）—— 调用方据此退回去显示静帧。
    playback_failed = Signal(str)

    MIN_SCALE = 0.05
    MAX_SCALE = 64.0
    WHEEL_ZOOM_STEP = 1.2
    SCROLL_STEP = 60.0
    TRACKPAD_ZOOM_SENSITIVITY = 0.005

    #: 内容被移出画面时，视口里至少还要留下的可见比例（宽、高分别算）。
    #: 见模块文档「内容可以移出画面，但留一条底线」。
    MIN_VISIBLE_RATIO = 0.25
    #: 每秒最多处理多少帧：源可能是 120fps 的录屏，显示器刷新率没那么高，
    #: 逐帧转换也不划算 —— 超过速率的帧直接丢（最新替旧）。
    MAX_FPS = 60

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("MediaViewer")
        self._pixmap = QPixmap()
        #: 无图占位：``(大类型字符串, 附加说明)``；``None`` = 没有占位（就空着）。
        #: 取值来自 ``MediaTypeService``，由 presenter 经 ``Detail`` 传进来 ——
        #: 本视图不认识服务，也不判断格式。
        #:
        #: **只有 presenter 明确说"这类资产预览不了"时才会被设上**；图片"还没
        #: 加载好 / 文件不在"时它保持 ``None``，视图就是一片空白 —— 那两种状态
        #: 不该画成同一个样子。
        self._placeholder: tuple[str, str] | None = None
        #: 占位外观（图标 + 文案模板），由 presenter 从 ``[ui]`` 推过来。
        self._placeholder_style: PlaceholderStyle = DEFAULT_PLACEHOLDER_STYLE
        #: 占位图标的解码缓存：``(路径, 边长) → QPixmap``（每帧重解码 SVG 太贵）。
        self._placeholder_pixmaps: dict[tuple[str, int], QPixmap] = {}
        self._scale = 1.0
        self._offset = QPointF(0.0, 0.0)
        self._dragging = False
        self._drag_pos = QPointF()
        #: 上次发过信号的缩放比例（去抖用，避免每次都重绘外部 HUD）。
        self._emitted_scale = 1.0

        # ---- 播放控件条 ----
        #: 当前装着的进度条（内部造的或外部交进来的）；``None`` = 还没装。
        self._progress_bar: QWidget | None = None
        #: 这条进度条是**我们造的**吗 —— 决定拆下来时要不要删掉它
        #: （Qt 的滚动条同一条规矩：自己造的自己收，外部交进来的只解绑）。
        self._owns_progress_bar = False
        #: 音量条（懒创建：父控件要等窗口层级稳定了才知道是谁）。
        self._volume_bar: MediaVolumeBar | None = None
        #: 控件条是否可见（由 :meth:`set_controls_visible` 控制）。
        self._controls_visible = False
        #: 控件条上的三个状态（位置 / 音量 / 静音）。存在这层是因为换进度条 /
        #: 还没装控件条时状态也要留住：新装上的那条一上来就是对的。
        self._position = 0.0
        self._volume = 1.0
        self._muted = False

        # ---- 视频播放（懒创建：不是每个视图实例都装了 QtMultimedia）----
        #: ``QMediaPlayer`` / ``QAudioOutput`` / ``QVideoSink``；``None`` = 还没播过。
        self._player: Any = None
        self._audio: Any = None
        self._sink: Any = None
        #: 正在播（或停在这一帧上）的文件路径；``""`` = 没有视频。
        self._video_path = ""
        #: 最近一帧（``QImage``）。和 ``_pixmap`` 二选一：有它就按视频画。
        self._video_image: QImage | None = None
        #: 播放时长（毫秒）。进度条的 0..1 就是 ``position / duration``。
        self._duration_ms = 0
        self._playing = False
        #: 按下时记下位置，抬起时用来分辨"点击（播放/暂停）"与"拖动（平移）"。
        self._press_pos = QPointF()
        self._dragged = False
        #: 帧转换的调度状态：串行（一次一个）、最新替旧（慢的时候自动降帧）。
        self._frame_busy = False
        self._pending_frame: Any = None
        self._last_frame_at = 0.0
        self._frame_pool: Any = None
        #: 视频代次：换文件 / 停播时 +1，用来丢掉"上一份文件的迟到帧"。
        self._video_generation = 0
        #: worker → GUI 的**邮箱**（带锁的一格）：worker 只写，GUI 线程的定时器来取。
        self._frame_lock = threading.Lock()
        self._frame_mailbox: tuple[Any, int] | None = None
        self._frame_timer: QTimer | None = None

        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)

    # ------------------------------------------------------------- 缩放信号
    @property
    def effective_scale(self) -> float:
        """当前有效缩放比例（显示像素 / 图片像素）。"""
        return self._effective_scale()

    def _emit_zoom_changed(self) -> None:
        """有效比例变了才发：resize / 换图都会改 fit 比例，这里统一收口。"""
        scale = self._effective_scale()
        if abs(scale - self._emitted_scale) < 1e-6:
            return
        self._emitted_scale = scale
        self.zoom_changed.emit(scale)

    # ------------------------------------------------------------- 数据接口
    def clear(self) -> None:
        self.set_pixmap(QPixmap())

    def reset_view(self) -> None:
        """回到「适应窗口 + 居中」（缩放与平移一起复位）。"""
        self._scale = 1.0
        self._offset = QPointF(0.0, 0.0)
        self.update()
        self._emit_zoom_changed()

    # ------------------------------------------------------------- 键盘缩放
    def zoom_step(self, factor: float) -> bool:
        """以视口中心为锚点缩放；返回视图是否真的变了。"""
        if not self._has_content():
            return False
        before = self._scale
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        self._zoom_to(self._scale * float(factor), center)
        return abs(self._scale - before) > 1e-9

    def zoom_in(self) -> bool:
        return self.zoom_step(self.WHEEL_ZOOM_STEP)

    def zoom_out(self) -> bool:
        return self.zoom_step(1.0 / self.WHEEL_ZOOM_STEP)

    def zoom_fit(self) -> bool:
        """适应窗口（``Ctrl+0``）：恢复 fit 缩放与居中。"""
        changed = abs(self._scale - 1.0) > 1e-9 or self._offset != QPointF()
        self.reset_view()
        return changed

    def zoom_actual(self) -> bool:
        """1:1（``Ctrl+1``）：按像素显示，锚点仍然是视口中心。"""
        if not self._has_content():
            return False
        fit = max(self._fit_scale(), 1e-6)
        before = self._scale
        center = QPointF(self.width() / 2.0, self.height() / 2.0)
        self._offset = QPointF(0.0, 0.0)
        self._zoom_to(1.0 / fit, center)
        return abs(self._scale - before) > 1e-9

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        """换一张图（**换资产就走这里**）：缩放与平移一并复位。

        它同时是「切换资产」的唯一入口 —— 所以视图状态不跨资产存活：从一张
        图上拖动 / 放大，换到下一张时回到适应窗口居中。有图就没有占位了。

        换成图片就意味着**不播了**：正在播的视频会被停掉（否则声音会跟着
        上一张资产响下去）。
        """
        self.stop_video()
        self._pixmap = QPixmap() if pixmap is None else QPixmap(pixmap)
        self._placeholder = None
        self.reset_view()

    # ------------------------------------------------------------- 无图占位
    def set_placeholder_style(self, style: PlaceholderStyle | None) -> None:
        """装占位外观（``None`` = 默认：没有图标、文案是大类名）。

        由 presenter 从 ``[ui] unsupported_media_icon`` /
        ``[ui] unsupported_media_text`` 解析后推过来；换了风格会清掉图标缓存。
        """
        new_style = DEFAULT_PLACEHOLDER_STYLE if style is None else style
        if new_style == self._placeholder_style:
            return
        self._placeholder_style = new_style
        self._placeholder_pixmaps.clear()
        self.update()

    def placeholder_style(self) -> PlaceholderStyle:
        """当前的占位外观。"""
        return self._placeholder_style

    def set_placeholder(self, kind: str, detail: str = "") -> None:
        """显示"无图占位"（``kind`` = 大类型字符串，``detail`` 一般给 MIME）。

        调用顺序约定：先 :meth:`clear` 卸掉旧图，再 :meth:`set_placeholder`；
        :meth:`set_pixmap` 收到真图时会自动清掉占位。
        """
        self.stop_video()
        self._placeholder = (str(kind or "").strip().lower(), str(detail or ""))
        self.update()

    def clear_placeholder(self) -> None:
        """撤掉占位（回到"什么都没有"）。"""
        if self._placeholder is None:
            return
        self._placeholder = None
        self.update()

    def placeholder(self) -> tuple[str, str] | None:
        """当前占位（``None`` 表示没有）。供测试 / 诊断读取。"""
        return self._placeholder

    # ------------------------------------------------------------- 视频播放
    @staticmethod
    def supports_playback() -> bool:
        """这个环境装了 QtMultimedia 吗（PySide6 的 Addons 那一半）。

        ``False`` 时 :meth:`play_video` 直接返回 ``False``，调用方退回去显示
        抽出来的那一帧 —— **播不了不等于没有画面**。
        """
        try:
            from PySide6 import QtMultimedia  # noqa: F401
        except ImportError:
            return False
        return True

    def play_video(self, path: str) -> bool:
        """开始播 ``path``；返回"有没有把这份文件交给播放器"。

        同一个文件再次调用是"继续播"（暂停后接着放）；换了文件从当前位置归零
        重来，并且**视图状态复位**（与换图片同一条规矩：缩放 / 平移不跨资产）。
        """
        if not path or not self.supports_playback():
            return False
        self._ensure_player()
        if self._video_path != path:
            self.stop_video()
            self._video_path = path
            self._video_image = None
            self._pixmap = QPixmap()
            self._placeholder = None
            self._duration_ms = 0
            self.reset_view()
            self._player.setSource(QUrl.fromLocalFile(str(path)))
        # 视频一上来就要有控件条（进度 + 音量），否则用户连暂停都按不到
        if self._progress_bar is None:
            self.set_progress_bar()
        self.set_controls_visible(True)
        self._apply_audio_state()
        self._ensure_frame_timer().start()
        self._player.play()
        return True

    def pause_video(self) -> bool:
        """暂停（停在当前帧上）；没在播返回 ``False``。"""
        if self._player is None or not self._playing:
            return False
        self._player.pause()
        return True

    def toggle_playback(self) -> bool:
        """播放 / 暂停切换；没有视频时返回 ``False``。"""
        if self._player is None or not self._video_path:
            return False
        if self._playing:
            self._player.pause()
        else:
            self._player.play()
        return True

    def stop_video(self) -> None:
        """停掉播放并松开文件（换资产 / 关页时调用）。

        没在播时是 no-op（图片资产每次 ``set_pixmap`` 都会走到这儿）。
        """
        if self._player is None:
            return
        if not self._video_path:
            return
        self._video_path = ""
        self._video_image = None
        self._duration_ms = 0
        # 代次 +1：worker 里正在转的那一帧（或邮箱里那一帧）都作废
        self._video_generation += 1
        self._pending_frame = None
        with self._frame_lock:
            self._frame_mailbox = None
        if self._frame_timer is not None:
            self._frame_timer.stop()
        try:
            self._player.stop()
            self._player.setSource(QUrl())
        except RuntimeError:  # 播放器已经随控件销毁
            pass
        self._set_playing(False)
        self.set_controls_visible(False)
        self.hide_volume_bar()
        self.update()

    def is_playing(self) -> bool:
        """当前是否在播。"""
        return self._playing

    def video_path(self) -> str:
        """正在播（或停在这一帧）的文件；没有视频时是空串。"""
        return self._video_path

    def has_video(self) -> bool:
        """当前显示的是不是视频（哪怕还只有一帧）。"""
        return bool(self._video_path)

    def duration_ms(self) -> int:
        """当前视频时长（毫秒）；不知道时是 ``0``。"""
        return self._duration_ms

    def _ensure_player(self) -> None:
        """建播放器三件套并接上信号（只建一次）。"""
        if self._player is not None:
            return
        from PySide6.QtMultimedia import (
            QAudioOutput,
            QMediaPlayer,
            QVideoSink,
        )

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._sink = QVideoSink(self)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoSink(self._sink)
        self._sink.videoFrameChanged.connect(self._on_video_frame)
        self._player.positionChanged.connect(self._on_position_changed)
        self._player.durationChanged.connect(self._on_duration_changed)
        self._player.playbackStateChanged.connect(self._on_playback_state)
        self._player.errorOccurred.connect(self._on_player_error)

    # ---- 播放器 → 视图 ---------------------------------------------------
    def _on_video_frame(self, frame: Any) -> None:
        """sink 每解出一帧就进来（120fps 的源就是每秒一百多次）。

        这里**只做两件便宜事**：记住最新一帧、在没人转换时把活交给 worker。
        贵的 ``toImage()`` 在 worker 线程做（见模块文档）。
        """
        if not self.isVisible():
            # 详情页被盖住 / 切走：一帧都不转（声音照旧，画面停在上一次的位置）
            return
        now = time.monotonic()
        if now - self._last_frame_at < 1.0 / self.MAX_FPS:
            # 限流：显示器也画不了这么多帧，中间的直接丢
            return
        self._pending_frame = frame
        self._start_frame_conversion()

    def _start_frame_conversion(self) -> None:
        """把"最新那一帧"交给 worker 转换；已经在转就什么也不做（背压）。"""
        if self._frame_busy:
            return
        frame = self._pending_frame
        if frame is None:
            return
        self._pending_frame = None
        self._frame_busy = True
        self._last_frame_at = time.monotonic()
        if not self._is_software_frame(frame):
            # 硬件帧：转换要碰 RHI / 解码器上下文，只能在 GUI 线程就地做
            try:
                self._deliver_frame(frame.toImage(), self._video_generation)
            except Exception:  # noqa: BLE001 - 单帧失败不影响播放
                self._frame_busy = False
            return
        pool = self._frame_thread_pool()
        pool.start(_VideoFrameTask(
            frame, self._put_frame, self._video_generation))

    @staticmethod
    def _is_software_frame(frame: Any) -> bool:
        """是不是软件帧（``NoHandle``）—— 只有它能安全地在 worker 线程转。"""
        try:
            from PySide6.QtMultimedia import QVideoFrame

            return frame.handleType() == QVideoFrame.HandleType.NoHandle
        except Exception:  # noqa: BLE001 - 认不出就当硬件帧（走保守那条路）
            return False

    def _frame_thread_pool(self) -> Any:
        """帧转换专用池：**1 个线程**（串行 => 帧不乱序，也不跟别的任务抢 CPU）。"""
        if self._frame_pool is None:
            pool = QThreadPool(self)
            pool.setMaxThreadCount(1)
            self._frame_pool = pool
        return self._frame_pool

    def _put_frame(self, image: Any, generation: int) -> None:
        """**worker 线程**调用：把转好的帧放进邮箱（只写一格，最新替旧）。

        这里一个 Qt 调用都没有 —— 不 emit、不碰控件 —— 所以不会和 GUI 线程
        抢任何东西（见模块文档「帧转换不许在 GUI 线程做」）。
        """
        with self._frame_lock:
            self._frame_mailbox = (image, generation)

    def _ensure_frame_timer(self) -> QTimer:
        """GUI 线程的取帧定时器（只在有视频时跑）。"""
        if self._frame_timer is None:
            timer = QTimer(self)
            timer.setInterval(max(1, 1000 // self.MAX_FPS))
            timer.timeout.connect(self._drain_frame_mailbox)
            self._frame_timer = timer
        return self._frame_timer

    def _drain_frame_mailbox(self) -> None:
        """定时器槽（GUI 线程）：取走邮箱里那一帧贴上去，并接着转最新帧。"""
        with self._frame_lock:
            item = self._frame_mailbox
            self._frame_mailbox = None
        if item is None:
            return
        image, generation = item
        self._deliver_frame(image, generation)
        if self._pending_frame is not None:
            self._start_frame_conversion()

    def _deliver_frame(self, image: Any, generation: int) -> None:
        """把一帧放到视图上并请求重绘（GUI 线程）。"""
        self._frame_busy = False
        if generation != self._video_generation:
            return                      # 上一份文件的迟到帧：丢掉
        if not isinstance(image, QImage) or image.isNull():
            return
        first = self._video_image is None
        self._video_image = image
        if first:
            # 第一帧的尺寸就是画面尺寸：偏移按它夹一次（窗口尺寸可能早变了）
            self._clamp_offset()
        self.update()

    def _on_position_changed(self, position_ms: int) -> None:
        if self._duration_ms > 0:
            self.set_position(position_ms / self._duration_ms)

    def _on_duration_changed(self, duration_ms: int) -> None:
        self._duration_ms = max(0, int(duration_ms))
        if self._duration_ms > 0 and self._player is not None:
            self.set_position(self._player.position() / self._duration_ms)

    def _on_playback_state(self, state: Any) -> None:
        from PySide6.QtMultimedia import QMediaPlayer

        self._set_playing(state == QMediaPlayer.PlaybackState.PlayingState)

    def _set_playing(self, playing: bool) -> None:
        playing = bool(playing)
        if playing == self._playing:
            return
        self._playing = playing
        self.playback_state_changed.emit(playing)

    def _on_player_error(self, _error: Any, message: str = "") -> None:
        """解不开就报出去：调用方会退回去显示抽出来的那一帧。"""
        logger.warning(
            "media viewer: playback failed for %s: %s",
            self._video_path or "<none>", message)
        self.playback_failed.emit(str(message or "playback failed"))

    def _apply_audio_state(self) -> None:
        """把存着的音量 / 静音推给 ``QAudioOutput``。"""
        if self._audio is None:
            return
        self._audio.setVolume(_clamp_unit(self._volume))
        self._audio.setMuted(bool(self._muted))

    # ------------------------------------------------------------- 播放控件条
    @property
    def progress_bar(self) -> QWidget | None:
        """当前进度条（内部造的或外部交进来的）；还没装时 ``None``。"""
        return self._progress_bar

    def set_progress_bar(
            self,
            bar: QWidget | None = None,
            *,
            reparent: bool = True,
    ) -> QWidget:
        """装进度条：``None`` = 用内部默认那条，否则用外部创建的这一条。

        语义照抄 Qt 的 ``QAbstractScrollArea::setHorizontalScrollBar``：
        传进来的组件**所有权交给这层**（``reparent=True`` 时被收为子控件、由
        :meth:`_layout_children` 摆在底部那条线上），换下来时内部造的那条被
        删掉、外部交进来的只解绑（不删）。

        为什么要有 ``reparent=False``：进度条可能被**别的层挡住**（视图只是详情页
        内容区的一格，HUD / 状态栏压在它上面）。这种情况下宿主把它装在别处更合
        适（例如状态栏那一行），这里只驱动它的位置 / 音量状态、接它的信号，
        不动它的父子关系与几何。

        Args:
            bar: 进度条控件；``None`` = 造一条内部默认的
                （:class:`~albuswall.ui.widgets.view.media_progress_bar
                .MediaProgressBar`）。
            reparent: ``True`` = 收为子控件并由这层摆放（Qt 的做法）；``False`` =
                留在宿主放的地方，这层只驱动它。

        Returns:
            实际装上的进度条（``bar`` 或内部造的那条）。

        Raises:
            TypeError: ``bar`` 不是 ``QWidget``。
        """
        if bar is not None and not isinstance(bar, QWidget):
            raise TypeError(
                f"progress bar must be a QWidget, got {type(bar).__name__}")

        self._uninstall_progress_bar()

        owns = bar is None
        if owns:
            bar = MediaProgressBar(self)
        elif reparent and bar.parentWidget() is not self:
            # 收编：父控件一换，几何就归这层管（与原宿主解绑）
            bar.setParent(self)

        self._progress_bar = bar
        self._owns_progress_bar = owns
        self._connect_progress_bar(bar)
        self._sync_controls_state()
        self._layout_children()
        if self._controls_visible:
            bar.show()
            bar.raise_()
        else:
            bar.hide()
        return bar

    def _uninstall_progress_bar(self) -> None:
        """把当前进度条拆下来（内部造的删掉，外部的只解绑）。"""
        bar = self._progress_bar
        if bar is None:
            return
        self._disconnect_progress_bar(bar)
        self.hide_volume_bar()
        self._progress_bar = None
        if self._owns_progress_bar:
            bar.hide()
            bar.deleteLater()
        self._owns_progress_bar = False

    def _connect_progress_bar(self, bar: QWidget) -> None:
        """接上进度条的用户意图信号（组件可能不提供其中某个，缺就跳过）。

        连的是**本类的两个槽**，而不是把信号直接接到本类的信号上：拆下来时要
        按槽精确断开（``_disconnect_progress_bar``）—— 外部交进来的进度条上
        宿主自己的连接，不该被这一层顺手删掉。
        """
        seek = getattr(bar, "seek_requested", None)
        if seek is not None:
            seek.connect(self._on_bar_seek_requested)
        mute = getattr(bar, "mute_toggled", None)
        if mute is not None:
            mute.connect(self._on_bar_mute_toggled)
        button = getattr(bar, "volume_button", None)
        if button is not None:
            # 鼠标进按钮 → 音量条出现在它上方；离开时如果指针不在条子里就收起
            button.installEventFilter(self)

    def _on_bar_seek_requested(self, ratio: float) -> None:
        """进度条要求跳转：自己跳（有播放器时）**并且**把意图转出去。

        有 ``QMediaPlayer`` 就直接 ``setPosition``；外部也可以接
        :attr:`seek_requested` 做自己的事（例如将来换成外部播放器）。
        """
        clamped = _clamp_unit(ratio)
        if self._player is not None and self._duration_ms > 0:
            self._player.setPosition(int(clamped * self._duration_ms))
        self.seek_requested.emit(clamped)

    def _sync_controls_state(self) -> None:
        """把存着的状态（位置 / 音量 / 静音）推给当前装着的进度条。

        换进度条（内部造的 ↔ 外部交进来的）时调用：新装上来的那条一上来就是
        当前状态，不会"换了个条子进度就归零"。
        """
        bar = self._progress_bar
        if bar is None:
            return
        setter = getattr(bar, "set_position", None)
        if callable(setter):
            setter(self._position)
        mute = getattr(bar, "set_muted", None)
        if callable(mute):
            mute(self._muted)
        if self._volume_bar is not None:
            self._volume_bar.set_volume(self._volume)

    def _disconnect_progress_bar(self, bar: QWidget) -> None:
        """只断**这一层自己连的**那两条（宿主连的留着）。"""
        for name, slot in (
                ("seek_requested", self._on_bar_seek_requested),
                ("mute_toggled", self._on_bar_mute_toggled),
        ):
            signal = getattr(bar, name, None)
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):  # 没连过 / 已销毁
                pass
        button = getattr(bar, "volume_button", None)
        if button is not None:
            button.removeEventFilter(self)

    def _on_bar_mute_toggled(self, muted: bool) -> None:
        """进度条的音量按钮被按：记住状态、推给音频输出、再转出去。"""
        self._muted = bool(muted)
        if self._audio is not None:
            self._audio.setMuted(self._muted)
        self.mute_toggled.emit(self._muted)

    def controls_visible(self) -> bool:
        """控件条（进度条）当前是否显示。"""
        return self._controls_visible

    def set_controls_visible(self, visible: bool) -> None:
        """显示 / 收起控件条（没装进度条时是 no-op：不会替你造一条）。"""
        visible = bool(visible)
        self._controls_visible = visible
        bar = self._progress_bar
        if bar is None:
            return
        if visible:
            self._layout_children()
            bar.show()
            bar.raise_()
        else:
            self.hide_volume_bar()
            bar.hide()

    # ---- 状态推送（进度 / 音量 / 静音） ---------------------------------
    def set_position(self, value: float) -> None:
        """把当前播放位置（``0.0``–``1.0``）推给进度条。"""
        self._position = _clamp_unit(value)
        setter = getattr(self._progress_bar, "set_position", None)
        if callable(setter):
            setter(self._position)

    def position(self) -> float:
        """当前播放位置（``0.0``–``1.0``）；没有进度条时也能读（自己存着）。"""
        return self._position

    def set_volume(self, value: float) -> None:
        """把音量（``0.0``–``1.0``）推给音量条**和**音频输出。"""
        self._volume = _clamp_unit(value)
        if self._volume_bar is not None:
            self._volume_bar.set_volume(self._volume)
        if self._audio is not None:
            self._audio.setVolume(self._volume)

    def volume(self) -> float:
        """当前音量（``0.0``–``1.0``）。"""
        return self._volume

    def set_muted(self, muted: bool) -> None:
        """把静音态推给进度条的音量按钮**和**音频输出。"""
        self._muted = bool(muted)
        setter = getattr(self._progress_bar, "set_muted", None)
        if callable(setter):
            setter(self._muted)
        if self._audio is not None:
            self._audio.setMuted(self._muted)

    def is_muted(self) -> bool:
        """当前是否静音。"""
        return self._muted

    # ---- 音量条 ---------------------------------------------------------
    @property
    def volume_bar(self) -> MediaVolumeBar:
        """音量条（第一次访问 / 第一次需要它时才创建）。"""
        return self._ensure_volume_bar()

    def _ensure_volume_bar(self) -> MediaVolumeBar:
        """音量条：父控件是**所在窗口**（要浮在内容之上，不能被视图裁掉）。"""
        window = self.window()
        bar = self._volume_bar
        if bar is None:
            bar = MediaVolumeBar(window)
            bar.volume_changed.connect(self._on_volume_bar_changed)
            # 指针离开条子时收起（与离开音量按钮同一套判定，见 eventFilter）
            bar.installEventFilter(self)
            self._volume_bar = bar
            bar.set_volume(self._volume)
            bar.hide()
        elif bar.parentWidget() is not window:
            # 视图被移到了另一个窗口：音量条跟着走
            bar.setParent(window)
        return bar

    def _on_volume_bar_changed(self, value: float) -> None:
        """用户拖了音量条：落到音频输出，再转给外部订阅者。"""
        self._volume = _clamp_unit(value)
        if self._audio is not None:
            self._audio.setVolume(self._volume)
        self.volume_changed.emit(self._volume)

    def volume_bar_visible(self) -> bool:
        """音量条当前是否显示。"""
        return self._volume_bar is not None and not self._volume_bar.isHidden()

    def show_volume_bar(self) -> bool:
        """在音量按钮上方显示音量条；没有进度条 / 没有音量按钮时返回 ``False``。"""
        if self._volume_button() is None:
            return False
        bar = self._ensure_volume_bar()
        self._place_volume_bar()
        bar.show()
        bar.raise_()
        return True

    def hide_volume_bar(self) -> None:
        """收起音量条（没有时 no-op）。"""
        if self._volume_bar is not None:
            self._volume_bar.hide()

    def _volume_button(self) -> QWidget | None:
        """进度条上的音量按钮；没有进度条 / 组件没提供时 ``None``。"""
        return getattr(self._progress_bar, "volume_button", None)

    def _place_volume_bar(self) -> None:
        """把音量条摆到音量按钮上方（夹在窗口里，不被边缘裁掉）。"""
        button = self._volume_button()
        bar = self._volume_bar
        if button is None or bar is None:
            return
        anchor = QRect(button.mapToGlobal(QPoint(0, 0)), button.size())
        window = bar.parentWidget() or self.window()
        hint = bar.sizeHint()
        left = anchor.center().x() - hint.width() // 2
        top = anchor.top() - VOLUME_BAR_GAP - hint.height()
        origin = window.mapToGlobal(QPoint(0, 0))
        left = max(origin.x(), min(left, origin.x() + window.width() - hint.width()))
        top = max(origin.y(), min(top, origin.y() + window.height() - hint.height()))
        local = window.mapFromGlobal(QPoint(left, top))
        bar.setGeometry(local.x(), local.y(), hint.width(), hint.height())

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        """音量按钮的进出：进就显示音量条，离开时指针不在条子里就收起。"""
        if watched is self._volume_button():
            kind = event.type()
            if kind == QEvent.Type.Enter:
                self.show_volume_bar()
            elif kind == QEvent.Type.Leave:
                bar = self._volume_bar
                if bar is not None and not bar.underMouse():
                    self.hide_volume_bar()
            elif kind == QEvent.Type.Hide:
                self.hide_volume_bar()
        elif self._volume_bar is not None and watched is self._volume_bar:
            if event.type() == QEvent.Type.Leave:
                button = self._volume_button()
                if button is None or not button.underMouse():
                    self.hide_volume_bar()
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------- 几何
    def _content_size(self) -> QSize:
        """当前内容的显示尺寸：视频帧优先，其次图片；都没有时是空尺寸。

        「内容」可以是 ``QPixmap``（图片）或 ``QImage``（视频解出来的一帧），
        几何计算只认尺寸，所以缩放 / 平移 / 可见比例那套代码对两者完全共用。
        """
        if self._video_image is not None and not self._video_image.isNull():
            return self._video_image.size()
        if not self._pixmap.isNull():
            return self._pixmap.size()
        return QSize()

    def _has_content(self) -> bool:
        """有没有可画的内容（图片或视频帧）。"""
        return not self._content_size().isEmpty()

    def offset(self) -> QPointF:
        """当前平移偏移（视口中心为原点）；供测试 / 诊断读取。"""
        return QPointF(self._offset)

    def image_rect(self) -> QRectF:
        """内容在视口坐标系里的矩形（空图时是空矩形）。"""
        return self._image_rect()

    def _fit_scale(self) -> float:
        size = self._content_size()
        if size.isEmpty():
            return 1.0
        vw, vh = max(1, self.width()), max(1, self.height())
        pw, ph = size.width(), size.height()
        if pw <= 0 or ph <= 0:
            return 1.0
        return min(vw / pw, vh / ph)

    def _effective_scale(self) -> float:
        return self._fit_scale() * self._scale

    def _image_rect(self) -> QRectF:
        size = self._content_size()
        if size.isEmpty():
            return QRectF()
        s = self._effective_scale()
        w = size.width() * s
        h = size.height() * s
        cx = self.width() / 2.0 + self._offset.x()
        cy = self.height() / 2.0 + self._offset.y()
        return QRectF(cx - w / 2.0, cy - h / 2.0, w, h)

    def _max_offset(self) -> tuple[float, float]:
        """两个方向上允许的最大平移距离。

        约束不是「内容不许出画面」，而是「离开之后视口里还得剩下至少
        :data:`MIN_VISIBLE_RATIO` 的可见比例」：

        * 内容比这个下限大 —— 视口里留下 ``MIN_VISIBLE_RATIO`` 那么多；
        * 内容比这个下限还小 —— 整块内容必须留在视口里（否则就是"整块消失了"）。

        推导：内容的可视宽度 = ``[ix0, ix0+iw]`` 与 ``[0, vw]`` 的交集，要求它
        ``>= need``（``need = min(vw * ratio, iw)``），解得
        ``|offset| <= vw/2 + iw/2 - need``，而 ``offset = 0``（居中）恒满足。
        """
        size = self._content_size()
        if size.isEmpty():
            return 0.0, 0.0
        s = self._effective_scale()
        iw, ih = size.width() * s, size.height() * s
        vw, vh = float(max(1, self.width())), float(max(1, self.height()))
        need_x = min(vw * self.MIN_VISIBLE_RATIO, iw)
        need_y = min(vh * self.MIN_VISIBLE_RATIO, ih)
        return (
            max(0.0, vw / 2.0 + iw / 2.0 - need_x),
            max(0.0, vh / 2.0 + ih / 2.0 - need_y),
        )

    def _clamp_offset(self) -> None:
        if not self._has_content():
            self._offset = QPointF(0.0, 0.0)
            return
        mx, my = self._max_offset()
        self._offset = QPointF(
            max(-mx, min(mx, self._offset.x())),
            max(-my, min(my, self._offset.y())),
        )

    # ------------------------------------------------------------- 缩放

    def _zoom_to(self, new_scale: float, anchor: QPointF) -> None:
        new_scale = max(self.MIN_SCALE, min(self.MAX_SCALE, new_scale))
        if abs(new_scale - self._scale) < 1e-9:
            return
        old_eff = self._effective_scale()
        self._scale = new_scale
        new_eff = self._effective_scale()
        if old_eff > 0.0:
            ratio = new_eff / old_eff
            center = QPointF(self.width() / 2.0, self.height() / 2.0)
            delta = anchor - center - self._offset
            self._offset = self._offset + delta * (1.0 - ratio)
        self._clamp_offset()
        self.update()
        self._emit_zoom_changed()

    # ------------------------------------------------------------- 事件

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self._has_content():
            event.ignore()
            return

        pixel = event.pixelDelta()
        angle = event.angleDelta()

        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if not pixel.isNull():
                factor = math.exp(pixel.y() * self.TRACKPAD_ZOOM_SENSITIVITY)
            else:
                factor = self.WHEEL_ZOOM_STEP ** (angle.y() / 120.0)
            if abs(factor - 1.0) > 1e-6:
                self._zoom_to(self._scale * factor, event.position())
            event.accept()
            return

        if not pixel.isNull():
            dx, dy = float(pixel.x()), float(pixel.y())
        else:
            dx = angle.x() / 120.0 * self.SCROLL_STEP
            dy = angle.y() / 120.0 * self.SCROLL_STEP

        if dx or dy:
            self._offset -= QPointF(dx, dy)
            self._clamp_offset()
            self.update()
        event.accept()

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QNativeGestureEvent):
            g = event.gestureType()

            if g == Qt.NativeGestureType.ZoomNativeGesture:
                factor = 1.0 + event.value()
                if factor > 0.0:
                    self._zoom_to(self._scale * factor, event.position())
                return True

            if g == Qt.NativeGestureType.PanNativeGesture:
                d = event.delta()
                self._offset += QPointF(d.x(), d.y())
                self._clamp_offset()
                self.update()
                return True

        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if (
                event.button() in (
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.MiddleButton,
        )
                and self._has_content()
        ):
            self._dragging = True
            self._drag_pos = event.position()
            self._press_pos = event.position()
            self._dragged = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            delta = event.position() - self._drag_pos
            self._drag_pos = event.position()
            if (event.position() - self._press_pos).manhattanLength() > CLICK_SLOP:
                self._dragged = True
            self._offset += delta
            self._clamp_offset()
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.button() in (
                Qt.MouseButton.LeftButton,
                Qt.MouseButton.MiddleButton,
        ):
            was_click = not self._dragged and event.button() == (
                Qt.MouseButton.LeftButton)
            self._dragging = False
            self._dragged = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if was_click and self.has_video():
                # 视频上一按 = 播放 / 暂停（与"按住拖动平移"按位移阈值区分）
                self.toggle_playback()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if not self._has_content():
            return super().mouseDoubleClickEvent(event)

        if abs(self._scale - 1.0) > 1e-3:
            self.reset_view()
        else:
            original = 1.0 / max(self._fit_scale(), 1e-6)
            self._zoom_to(original, event.position())

        return event.accept()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._clamp_offset()
        self._layout_children()
        self.update()
        self._emit_zoom_changed()

    def _layout_children(self) -> None:
        """摆内部进度条（外部的那些不归这层管），并跟着挪音量条。"""
        bar = self._progress_bar
        if bar is not None and self._owns_progress_bar:
            hint = bar.sizeHint()
            height = max(1, hint.height())
            width = max(1, self.width() - 2 * CONTROL_MARGIN)
            bar.setGeometry(
                CONTROL_MARGIN,
                max(0, self.height() - CONTROL_MARGIN - height),
                width,
                height,
            )
        if self.volume_bar_visible():
            self._place_volume_bar()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._video_image is not None and not self._video_image.isNull():
            painter = QPainter(self)
            painter.setRenderHint(
                QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(
                self._image_rect(),
                self._video_image,
                QRectF(self._video_image.rect()),
            )
            return
        if self._pixmap.isNull():
            self._paint_placeholder()
            return

        painter = QPainter(self)
        painter.setRenderHint(
            QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(
            self._image_rect(),
            self._pixmap,
            QRectF(self._pixmap.rect()),
        )

    def _placeholder_pixmap(self, path: str) -> QPixmap | None:
        """取占位图标（按边长缓存）：``None`` = 没有图标（文案照画）。

        每帧重解码一张 SVG 是这里唯一可能变慢的地方，所以按 ``(路径, 边长)``
        缓存；解不开的空图也记下来，不会每帧重试。
        """
        if not path:
            return None
        edge = max(1, min(self.width(), self.height()))
        side = max(1, int(round(edge * PLACEHOLDER_ICON_RATIO)))
        key = (path, side)
        if key in self._placeholder_pixmaps:
            cached = self._placeholder_pixmaps[key]
            return None if cached.isNull() else cached
        icon = QIcon(path)
        pixmap = QPixmap() if icon.isNull() else icon.pixmap(side, side)
        self._placeholder_pixmaps[key] = pixmap
        return None if pixmap.isNull() else pixmap

    def _paint_placeholder(self) -> None:
        """画无图占位：**图标 + 文案 + 一行淡色说明**，整块垂直居中。

        三块都取自 :class:`PlaceholderStyle` 与服务给的口径（``kind`` / ``mime``）：

        * 图标 —— ``[ui] unsupported_media_icon``（默认那张哭脸的媒体文件）；
        * 文案 —— ``[ui] unsupported_media_text`` 渲染 ``{kind}`` 的结果；
        * 说明 —— 资产自己的 MIME（不受配置控制，它是事实不是外观）。

        没有占位（``_placeholder is None``）时**什么都不画** —— 与改造前一致。
        这一条是硬约束：图片"还没加载好 / 文件不在"时 presenter 根本不会调
        :meth:`set_placeholder`，所以那种情况空着，不会被误当成"类型不支持"。
        """
        if self._placeholder is None:
            return
        kind, detail = self._placeholder
        style = self._placeholder_style
        label = style.label_for(kind)
        icon = self._placeholder_pixmap(style.icon)
        if not label and not detail and icon is None:
            return

        edge = max(1, min(self.width(), self.height()))
        main_font = QFont(self.font())
        main_font.setBold(True)
        main_font.setPointSizeF(max(9.0, edge * PLACEHOLDER_TEXT_RATIO / 1.33))
        detail_font = QFont(main_font)
        detail_font.setBold(False)
        detail_font.setPointSizeF(
            max(7.0, main_font.pointSizeF() * PLACEHOLDER_DETAIL_RATIO))

        painter = QPainter(self)
        try:
            painter.setRenderHint(
                QPainter.RenderHint.TextAntialiasing, True)
            rect = QRectF(self.rect())

            # 三块各自的高度（没有的那块是 0）
            main_height = 0.0
            if label:
                painter.setFont(main_font)
                main_height = float(painter.fontMetrics().height())
            detail_height = 0.0
            if detail:
                painter.setFont(detail_font)
                detail_height = float(painter.fontMetrics().height())
            icon_height = float(icon.height()) if icon is not None else 0.0

            heights = [h for h in (icon_height, main_height, detail_height) if h]
            gap = max(4.0, (max(heights) if heights else edge * 0.05) * 0.25)
            total = sum(heights) + gap * max(0, len(heights) - 1)
            cursor = rect.center().y() - total / 2.0

            if icon is not None:
                painter.drawPixmap(
                    QPointF(
                        rect.center().x() - icon.width() / 2.0, cursor),
                    icon,
                )
                cursor += icon_height + gap

            if label:
                painter.setFont(main_font)
                painter.setPen(PLACEHOLDER_COLOR)
                painter.drawText(
                    QRectF(rect.left(), cursor, rect.width(), main_height),
                    int(Qt.AlignmentFlag.AlignCenter),
                    label,
                )
                cursor += main_height + gap

            if detail:
                painter.setFont(detail_font)
                painter.setPen(PLACEHOLDER_DETAIL_COLOR)
                painter.drawText(
                    QRectF(rect.left(), cursor, rect.width(), detail_height),
                    int(Qt.AlignmentFlag.AlignCenter),
                    detail,
                )
        finally:
            painter.end()


def _clamp_unit(value: object) -> float:
    """把任意数值夹到 ``0.0``–``1.0``（脏数据 / NaN 视为 ``0.0``）。"""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if number != number:  # NaN
        return 0.0
    return max(0.0, min(1.0, number))
