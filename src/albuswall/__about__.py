#
"""
AlbusWall - Hyprland Image Gallery
Your wall of memories, frame by frame.
A clean grid gallery for your ricing shots.

Additional subtitles:
...
"""
from importlib.metadata import version, PackageNotFoundError

__title__ = "AlbusWall"
__author__ = "Zer0x70e8"
__license__ = "MIT"
__version__ = "1.1.1"

#: 主配置文件名：**唯一**定义点。
#:
#: 配置器（``configue.bootstrap``）注册的就是它，``[log]`` / 服务段的声明也以它
#: 为 ``file`` 键；写死在别处就会出现「声明登记 A 文件、装配读 B 文件」。
__config_file_name__ = "config.ini"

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
