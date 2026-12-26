# albuswall/ui/viewer/image_loader.py
"""异步图片加载：QThreadPool + QRunnable + 分级 PixmapCache。

线程模型
--------
- worker 线程只做 ``QImageReader -> QImage``（视频走 ffmpeg 抽帧，见
  :func:`_video_frame_image`），**绝不触碰** QPixmap / QCache；
- 所有 QPixmap 构造与缓存写入都被排队回 GUI 线程执行；
- 每个请求携带 ``token``，调用方切资产时 ``cancel(token)`` 即可丢弃过期结果。
"""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import (
    QObject,
    QRunnable,
    QSize,
    Qt,
    QThreadPool,
    Signal,
    Slot,
)
from PySide6.QtGui import QImage, QImageReader, QPixmap

from albuswall.infrastructure.lru_cache import LRUCache
from albuswall.log import getLogger

logger = getLogger(__name__)


def _pixmap_bytes(pm: QPixmap) -> int:
    return max(1, pm.width() * pm.height() * 4)


# --------------------------------------------------------------------------- #
# 分级 LRU 缓存
# --------------------------------------------------------------------------- #
class PixmapCache:
    def __init__(self, full_budget_mb: int = 256, thumb_budget_mb: int = 64) -> None:
        self._full = LRUCache[str, QPixmap](
            max_cost=full_budget_mb * 1024 * 1024,
            cost_of=_pixmap_bytes,
        )
        self._thumb = LRUCache[str, QPixmap](
            max_cost=thumb_budget_mb * 1024 * 1024,
            cost_of=_pixmap_bytes,
        )

    @staticmethod
    def _thumb_key(path: str, size: int) -> str:
        return f"{path}\x00{size}"

    def get_full(self, path: str) -> QPixmap | None:
        pm = self._full.get(path)
        return pm if pm is not None and not pm.isNull() else None

    def put_full(self, path: str, pixmap: QPixmap) -> None:
        if not pixmap.isNull():
            self._full[path] = QPixmap(pixmap)

    def get_thumb(self, path: str, size: int) -> QPixmap | None:
        pm = self._thumb.get(self._thumb_key(path, size))
        return pm if pm is not None and not pm.isNull() else None

    def put_thumb(self, path: str, size: int, pixmap: QPixmap) -> None:
        if not pixmap.isNull():
            self._thumb[self._thumb_key(path, size)] = QPixmap(pixmap)

    def clear(self) -> None:
        self._full.clear()
        self._thumb.clear()

    def remove_full(self, path: str) -> None:
        self._full.remove(path)


#: 视频抽帧的长边上限（像素）。大图按**原分辨率**抽（2K 的片子就是 2560 宽），
#: 但 8K 的源整帧解出来是 7680×4320×4 ≈ 130MB —— 一帧就把缓存吃光。压到 4K
#: 之后绝大多数片子仍是 1:1 原分辨率，而内存有个上限。
VIDEO_FRAME_MAX_EDGE = 4096


def _video_frame_image(path: str) -> QImage:
    """视频文件 → 抽一帧的 ``QImage``（失败返回空图）。

    为什么在加载器里而不是 presenter 里：抽帧要解好几 MB 的视频，必须留在
    worker 线程；presenter 只负责**说**"这条要抽帧"（它问类型服务才知道）。

    分层约定：``ui/widgets`` 不许 import ``albuswall.service``（见
    ``tests/test_ui/test_layering.py``），所以这里只能拿"要不要抽帧"这个
    **布尔**，不能自己去判断格式 —— 判据在 presenter 那边（``MediaPlan``）。
    """
    from albuswall.utils.video import (
        FfmpegUnavailable,
        VideoFrameError,
        extract_frame,
    )

    try:
        frame = extract_frame(path, max_edge=VIDEO_FRAME_MAX_EDGE)
    except FfmpegUnavailable as exc:
        # 环境问题（没装 ffmpeg）：不是文件坏了，日志里要分得清
        logger.warning("image loader: no ffmpeg for %s: %s", path, exc)
        return QImage()
    except VideoFrameError as exc:
        logger.warning("image loader: no frame in %s: %s", path, exc)
        return QImage()
    try:
        return _qimage_from_pil(frame)
    finally:
        try:
            frame.close()
        except Exception:  # noqa: BLE001 - 关闭失败不该影响结果
            pass


def _qimage_from_pil(frame) -> QImage:
    """``PIL.Image`` → ``QImage``（RGBA 8888，深拷贝脱离 PIL 的缓冲区）。"""
    rgba = frame
    try:
        if rgba.mode != "RGBA":
            rgba = frame.convert("RGBA")
        data = rgba.tobytes("raw", "RGBA")
        image = QImage(
            data, rgba.width, rgba.height, rgba.width * 4,
            QImage.Format.Format_RGBA8888,
        )
        # copy() 让 QImage 自己持有像素：``data`` 是 Python bytes，出了作用域
        # 就没了，不 copy 的话后续绘制读到的是野指针。
        return image.copy()
    finally:
        if rgba is not frame:
            try:
                rgba.close()
            except Exception:  # noqa: BLE001
                pass


# --------------------------------------------------------------------------- #
# 加载任务
# --------------------------------------------------------------------------- #
class _ImageTask(QRunnable):
    KIND_FULL = "full"
    KIND_THUMB = "thumb"
    KIND_PREFETCH = "prefetch"

    #: 预取任务的 token 前缀（见 :meth:`ImageLoader.prefetch_full`）——
    #: :meth:`ImageLoader.cancel_prefetch` 靠它把"过期预取"一次性作废。
    PREFETCH_TOKEN_PREFIX = "__prefetch__:"

    __slots__ = (
        "_loader", "_path", "_token", "_kind", "_size", "_video_frame",
        "_cancelled",
    )

    def __init__(self, loader, path, token, kind, size=0, video_frame=False):
        super().__init__()
        self._loader = loader
        self._path = path
        self._token = token
        self._kind = kind
        self._size = size
        #: ``True`` = 不解码图片，改成让 ffmpeg 抽一帧（视频的"大图"）
        self._video_frame = bool(video_frame)
        self._cancelled = False
        self.setAutoDelete(True)

    @property
    def path(self):
        return self._path

    @property
    def token(self):
        return self._token

    @property
    def kind(self):
        return self._kind

    @property
    def cancelled(self):
        return self._cancelled

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        if self._cancelled:
            return
        if self._video_frame:
            # 视频：没有"整段解码"这回事，抽一帧出来当大图
            image = _video_frame_image(self._path)
            if self._cancelled:
                return
            if image.isNull():
                self._loader.emit_failed(self._token, self._path, self._kind)
            else:
                self._loader.emit_image(
                    self._token, self._path, self._kind, self._size, image)
            return
        reader = QImageReader(self._path)
        reader.setAutoTransform(True)
        if self._kind == self.KIND_THUMB and self._size > 0:
            src = reader.size()
            if src.isValid() and src.width() > 0 and src.height() > 0:
                if src.width() > self._size or src.height() > self._size:
                    reader.setScaledSize(src.scaled(
                        QSize(self._size, self._size),
                        Qt.AspectRatioMode.KeepAspectRatio,
                    ))
        image = reader.read()
        if self._cancelled:
            return
        if image.isNull():
            self._loader.emit_failed(self._token, self._path, self._kind)  # 已改为公开
        else:
            self._loader.emit_image(  # 已改为公开
                self._token, self._path, self._kind, self._size, image)


# --------------------------------------------------------------------------- #
# 加载器
# --------------------------------------------------------------------------- #
class ImageLoader(QObject):
    """基于 QThreadPool + QRunnable 的异步图片加载器。

    对外信号
    --------
    - ``full_loaded(token, QPixmap)``
    - ``thumb_loaded(token, QPixmap)``
    - ``load_failed(token, path)``

    对外方法
    --------
    - ``load_full(path, token)``
    - ``load_thumb(path, size, token)``
    - ``prefetch_full(path)``  只写缓存，不发信号
    - ``cancel(token)`` / ``cancel_all()``
    """

    full_loaded = Signal(str, QPixmap)  # token, pixmap
    thumb_loaded = Signal(str, QPixmap)  # token, pixmap
    load_failed = Signal(str, str)  # token, path

    # 内部通道：worker -> GUI。QImage 隐式共享，跨线程排队是安全的。
    _image_ready = Signal(str, str, str, int, object)
    _task_failed = Signal(str, str, str)

    DEFAULT_THREADS = 4

    def __init__(
            self,
            cache: Optional[PixmapCache] = None,
            parent: Optional[QObject] = None,
            thread_count: int = DEFAULT_THREADS,
    ) -> None:
        super().__init__(parent)

        self._cache = cache if cache is not None else PixmapCache()

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(thread_count)))

        # token -> 进行中的任务；同 token 的新请求会取消旧任务
        self._tasks: dict[str, _ImageTask] = {}
        # 已经排队的 prefetch path，避免重复排队
        self._prefetching: set[str] = set()
        self._lock = threading.Lock()

        # 由 worker 线程 emit → 队列投递到 GUI 线程执行
        self._image_ready.connect(self._on_image_ready)
        self._task_failed.connect(self._on_task_failed)

    # ------------------------------------------------------------------ API
    # ---- 公开 emit 接口（供 _ImageTask 调用）----
    def emit_image(self, token, path, kind, size, image):
        self._image_ready.emit(token, path, kind, size, image)

    def emit_failed(self, token, path, kind):
        self._task_failed.emit(token, path, kind)

    @property
    def cache(self) -> PixmapCache:
        return self._cache

    def load_full(
            self, path: str, token: str, *, video_frame: bool = False,
    ) -> None:
        """异步加载原图。缓存命中时**同步** emit ``full_loaded``。

        Args:
            path: 源文件路径。
            token: 本次请求的令牌（切资产时 ``cancel(token)`` 丢弃过期结果）。
            video_frame: ``True`` = 这不是图片，让 ffmpeg 抽一帧当"大图"
                （视频）。判据不在这里 —— 加载器不认识格式，由 presenter 说。
        """
        if not path:
            self.load_failed.emit(token, "")
            return

        cached = self._cache.get_full(path)
        if cached is not None:
            self.full_loaded.emit(token, cached)
            return

        self._submit(_ImageTask(
            self, path, token, _ImageTask.KIND_FULL,
            video_frame=video_frame))

    def load_thumb(self, path: str, size: int, token: str) -> None:
        """异步加载缩略图。缓存命中时**同步** emit ``thumb_loaded``。"""
        if not path:
            self.load_failed.emit(token, "")
            return

        cached = self._cache.get_thumb(path, size)
        if cached is not None:
            self.thumb_loaded.emit(token, cached)
            return

        self._submit(_ImageTask(
            self, path, token, _ImageTask.KIND_THUMB, size))

    def prefetch_full(self, path: str, *, video_frame: bool = False) -> None:
        """后台预热原图缓存，不发任何信号（``video_frame`` 同 :meth:`load_full`）。"""
        if not path:
            return
        if self._cache.get_full(path) is not None:
            return

        token = f"{_ImageTask.PREFETCH_TOKEN_PREFIX}{path}"
        with self._lock:
            if path in self._prefetching:
                return
            self._prefetching.add(path)

        task = _ImageTask(
            self, path, token, _ImageTask.KIND_PREFETCH,
            video_frame=video_frame)
        with self._lock:
            self._tasks[token] = task
        self._pool.start(task)

    def cancel(self, token: str) -> None:
        """取消指定 token 的在途任务（best-effort）。"""
        with self._lock:
            task = self._tasks.pop(token, None)
        if task is not None:
            task.cancel()

    def cancel_prefetch(self) -> int:
        """作废全部**在途预取**，返回取消条数（当前正在看的那张不受影响）。

        为什么需要它：翻页时每张资产都会预取"上/下一张"原图（各一次全分辨率
        解码，实测中位 ~180ms、大图 230–300ms）。快速连翻时会攒下一串已经
        没人要的预取，把 4 个解码线程钉在满负荷上 —— 用户看到的就是风扇狂转。
        当前展示的那张由 :meth:`cancel` 按 token 管，这里只清预取。
        """
        prefix = _ImageTask.PREFETCH_TOKEN_PREFIX
        with self._lock:
            doomed = [
                token for token in self._tasks if token.startswith(prefix)
            ]
            tasks = [self._tasks.pop(token) for token in doomed]
            self._prefetching.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            # 还没被 worker 领走的排队 runnable 也一并丢掉
            self._pool.clear()
        return len(tasks)

    def cancel_all(self) -> None:
        with self._lock:
            tasks = list(self._tasks.values())
            self._tasks.clear()
        for task in tasks:
            task.cancel()
        # 清掉还没被 worker 领走的排队 runnable
        self._pool.clear()

    def shutdown(self, wait_ms: int = 3000) -> None:
        """退出前调用：取消全部在途任务并等待 worker 回收。"""
        self.cancel_all()
        self._pool.waitForDone(wait_ms)

    # -------------------------------------------------------------- 内部

    def _submit(self, task: _ImageTask) -> None:
        # 同一 token 的旧任务作废（例如同一位置快速触发多次）
        self.cancel(task.token)
        with self._lock:
            self._tasks[task.token] = task
        self._pool.start(task)

    # ---- worker 线程侧：只发信号 ------------------------------------------

    def _emit_image(
            self,
            token: str,
            path: str,
            kind: str,
            size: int,
            image: QImage,
    ) -> None:
        self._image_ready.emit(token, path, kind, size, image)

    def _emit_failed(self, token: str, path: str, kind: str) -> None:
        self._task_failed.emit(token, path, kind)

    # ---- GUI 线程侧 -------------------------------------------------------

    @Slot(str, str, str, int, object)
    def _on_image_ready(
            self,
            token: str,
            path: str,
            kind: str,
            size: int,
            image: QImage,
    ) -> None:
        with self._lock:
            task = self._tasks.pop(token, None)

        is_prefetch = kind == _ImageTask.KIND_PREFETCH
        if is_prefetch:
            self._finish_prefetch(path)

        if task is None or task.cancelled:
            # 已被取消 / 过期结果，直接丢弃
            return

        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            if not is_prefetch:
                self.load_failed.emit(token, path)
            return

        if kind == _ImageTask.KIND_THUMB:
            self._cache.put_thumb(path, size, pixmap)
            self.thumb_loaded.emit(token, pixmap)
        else:
            # FULL 与 PREFETCH 共用原图缓存
            self._cache.put_full(path, pixmap)
            if kind == _ImageTask.KIND_FULL:
                self.full_loaded.emit(token, pixmap)

    @Slot(str, str, str)
    def _on_task_failed(self, token: str, path: str, kind: str) -> None:
        # 「详情页空白 / 缩略图空着」的唯一线索就在这里：以前整条链路（worker 失败
        # → load_failed → 槽里 clear_image）一个字都不打，界面只能看出"没图"。
        # 一次失败一行 WARNING（带路径、种类、token），prefetch 降 DEBUG 免得刷屏。
        if kind == _ImageTask.KIND_PREFETCH:
            logger.debug(
                "image loader: prefetch failed path=%s token=%s", path, token,
            )
            self._finish_prefetch(path)
            with self._lock:
                self._tasks.pop(token, None)
            return

        with self._lock:
            task = self._tasks.pop(token, None)
        if task is None or task.cancelled:
            return
        logger.warning(
            "image loader: cannot load path=%s kind=%s token=%s",
            path, kind, token,
        )
        self.load_failed.emit(token, path)

    def _finish_prefetch(self, path: str) -> None:
        with self._lock:
            self._prefetching.discard(path)


_loader: ImageLoader | None = None
_cache: PixmapCache | None = None


def get_loader() -> ImageLoader | None:
    global _loader, _cache
    if _loader is None:
        _cache = PixmapCache(full_budget_mb=256, thumb_budget_mb=64)
        _loader = ImageLoader(cache=_cache, thread_count=4)
    return _loader


def get_cache() -> PixmapCache:
    global _cache
    get_loader()
    assert _cache is not None
    return _cache
