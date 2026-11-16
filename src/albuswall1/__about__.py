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
try:
    __version__ = version("albuswall1")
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
