#
"""
AlbusWall - Hyprland Image Gallery
Your wall of memories, frame by frame.
A clean grid gallery for your ricing shots.

Additional subtitles:
...
"""
from importlib.metadata import PackageNotFoundError, version

__title__ = "AlbusWall"
__author__ = "Zer0x70e8"
__license__ = "MIT"
__version__ = "1.3.0"

#: 主配置文件名
#: 配置器（``configue.bootstrap``）注册的就是它，``[log]`` / 服务段的声明也以它
#: 为 ``file`` 键；
__config_file_name__ = "config.ini"

#: 界面偏好的配置文件名：``[ui]`` 段（语言 / 主题 / 图标组合式）住在它自己的一份
#: 文件里，与主配置 ``config.ini`` 分开（只拆偏好，别的段仍在主配置）。
#: 主配置里只保留一条 ``[ui] theme`` 的**镜像行**，专供 ``${ui:theme}`` 插值
#: （见 ``albuswall.configue.bootstrap.UI_MIRROR_ITEMS``）。
__ui_config_file_name__ = "ui.ini"

#: 日志结构文件名（``logging.config`` 格式）：同样是**唯一**定义点。
#: ``log.bootstrap`` 的默认值、随包模板的落点、缺文件时的缺省路径都用它。
__log_config_file_name__ = "log_config.ini"

#: **配置资源**的版本号，与项目主版本（:data:`__version__`）**无关**。
#:
#: 只有 ``resources/config/`` 里模板的内容变了才 +1：它回答的是「用户配置目录里的
#: 那份默认配置是从哪一版资源播种的」，``infrastructure.seed`` 把它写进标识文件。
#: 4 版：模板加了 ``[plugin]`` 段（``main_loop`` —— 主循环用哪个选项）。
__config_resource_version__ = "4"

try:
    __version__ = version("albuswall")
except PackageNotFoundError:
    # noinspection broad-exception
    try:
        import tomllib
        from pathlib import Path

        _pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
        with _pyproject.open("rb") as f:
            __version__ = tomllib.load(f)["project"]["version"]
    except Exception:
        pass
_parts = __version__.split(".")
__version_info__ = (
    int(_parts[0]),
    int(_parts[1]),
    int(_parts[2].split("+")[0].split("a")[0].split("b")[0].split("rc")[0] or 0),
    "",
    "",
)

__minimum_python_version__ = (3, 11)
__maximum_python_version__ = (3, 14)
