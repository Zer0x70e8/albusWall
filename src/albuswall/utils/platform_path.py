# platform_path: the eight per-user application directories, per platform.

"""Cross-platform application directories: 8 user-level paths plus module constants.

Core guarantee: on one platform the 8 paths are **pairwise distinct**. Where two
concepts are naturally related (on Windows, ``state`` hangs off ``data``), one is a
*subdirectory* of the other — never the same directory, so writing or cleaning one
cannot damage the other.

Usage::

    from albuswall.utils import platform_path

    # 1) after setup, use the module constants
    platform_path.setup("MyApp", "MyCompany", create=True)
    print(platform_path.CACHE_DIR, platform_path.DATA_DIR)

    # 2) after setup, take the AppPaths struct
    paths = platform_path.setup("MyApp", "MyCompany")
    print(paths.config, paths.state)

    # 3) call the 8 functions directly (managing several applications at once)
    from albuswall.utils.platform_path import config_dir
    config_dir("OtherApp", "OtherCorp", create=True)

Layout (author="MyCompany", app="MyApp"; the parenthesized note is the relation to
the line above)::

    Windows
      cache       %LOCALAPPDATA%\\MyCompany\\MyApp\\Cache
      temp        %TEMP%\\MyCompany\\MyApp
      config      %APPDATA%\\MyCompany\\MyApp
      data        %LOCALAPPDATA%\\MyCompany\\MyApp            <- app root
      state       %LOCALAPPDATA%\\MyCompany\\MyApp\\State     (subdir of data)
      log         %LOCALAPPDATA%\\MyCompany\\MyApp\\Logs      (subdir of data)
      runtime     %LOCALAPPDATA%\\MyCompany\\MyApp\\Runtime   (subdir of data)
      preference  %APPDATA%\\MyCompany\\MyApp\\preference     (subdir of config)

    macOS
      cache       ~/Library/Caches/MyCompany/MyApp
      temp        $TMPDIR/MyCompany/MyApp
      config      ~/Library/Application Support/MyCompany/MyApp/config   (of data)
      data        ~/Library/Application Support/MyCompany/MyApp          <- app root
      state       ~/Library/Application Support/MyCompany/MyApp/state    (of data)
      log         ~/Library/Logs/MyCompany/MyApp
      runtime     $TMPDIR/MyCompany/MyApp/runtime                        (of temp)
      preference  ~/Library/Preferences/MyCompany/MyApp

    Linux / Unix
      cache       $XDG_CACHE_HOME/MyCompany/MyApp       (default ~/.cache/...)
      temp        $TMPDIR/MyCompany/MyApp
      config      $XDG_CONFIG_HOME/MyCompany/MyApp      (default ~/.config/...)
      data        $XDG_DATA_HOME/MyCompany/MyApp        (default ~/.local/share/...)
      state       $XDG_STATE_HOME/MyCompany/MyApp       (default ~/.local/state/...)
      log         $XDG_STATE_HOME/MyCompany/MyApp/log   (subdir of state)
      runtime     $XDG_RUNTIME_DIR/MyCompany/MyApp      (default /run/user/UID/...)
                  fallback: $TMPDIR/MyCompany/MyApp/runtime
      preference  $XDG_CONFIG_HOME/MyCompany/MyApp/preference  (subdir of config)
"""

from __future__ import annotations

import os
import sys
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional, Union

PathLike = Union[str, os.PathLike]

__all__ = [
    "AppPaths", "setup", "get_paths", "reset", "platform_name",
    "cache_dir", "temp_dir", "config_dir", "data_dir",
    "state_dir", "log_dir", "runtime_dir", "preference_dir",
    "CACHE_DIR", "TEMP_DIR", "CONFIG_DIR", "DATA_DIR",
    "STATE_DIR", "LOG_DIR", "RUNTIME_DIR", "PREFERENCE_DIR",
]

# Declared for type checkers; :func:`setup` fills them at runtime.
if TYPE_CHECKING:
    CACHE_DIR: Path
    TEMP_DIR: Path
    CONFIG_DIR: Path
    DATA_DIR: Path
    STATE_DIR: Path
    LOG_DIR: Path
    RUNTIME_DIR: Path
    PREFERENCE_DIR: Path

_CONSTANTS = {
    "cache": "CACHE_DIR",
    "temp": "TEMP_DIR",
    "config": "CONFIG_DIR",
    "data": "DATA_DIR",
    "state": "STATE_DIR",
    "log": "LOG_DIR",
    "runtime": "RUNTIME_DIR",
    "preference": "PREFERENCE_DIR",
}
_CONSTANT_NAMES = frozenset(_CONSTANTS.values())


# --------------------------------------------------------------------------- #
# internals
# --------------------------------------------------------------------------- #
def platform_name() -> str:
    """Canonical platform name: ``'windows'`` / ``'darwin'`` / ``'unix'``."""
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "darwin"
    return "unix"


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


def _env_or(var: Optional[str], default: str) -> Path:
    """Read ``var`` when it is an absolute path, else fall back to ``default``.

    Follows the XDG rule: an empty or non-absolute value counts as unset.
    """
    if var:
        v = os.environ.get(var)
        if v:
            expanded = os.path.expandvars(os.path.expanduser(v))
            if os.path.isabs(expanded):
                return Path(expanded)
    return _expand(default)


def _join(base: Path, app: str, author: Optional[str]) -> Path:
    parts = [p for p in (author, app) if p]
    return base.joinpath(*parts)


def _ensure(path: Path, *, private: bool = False) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if private:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


# --------------------------------------------------------------------------- #
# the 8 path functions
# --------------------------------------------------------------------------- #
def cache_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Cache directory: rebuildable data that may be deleted safely."""
    plat = platform_name()
    if plat == "windows":
        path = _join(_env_or("LOCALAPPDATA", r"~\AppData\Local"), app, author) / "Cache"
    elif plat == "darwin":
        path = _join(_expand("~/Library/Caches"), app, author)
    else:
        path = _join(_env_or("XDG_CACHE_HOME", "~/.cache"), app, author)
    return _ensure(path) if create else path


def temp_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Temporary directory: may be cleaned by the system after exit."""
    path = _join(Path(tempfile.gettempdir()), app, author)
    return _ensure(path) if create else path


def config_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Config directory: user-editable settings.

    On macOS it sits under the app data root as ``config/``, so it never coincides
    with data.
    """
    plat = platform_name()
    if plat == "windows":
        path = _join(_env_or("APPDATA", r"~\AppData\Roaming"), app, author)
    elif plat == "darwin":
        path = _join(_expand("~/Library/Application Support"), app, author) / "config"
    else:
        path = _join(_env_or("XDG_CONFIG_HOME", "~/.config"), app, author)
    return _ensure(path) if create else path


def data_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Data directory: persistent user-produced data (saves, databases, media)."""
    plat = platform_name()
    if plat == "windows":
        path = _join(_env_or("LOCALAPPDATA", r"~\AppData\Local"), app, author)
    elif plat == "darwin":
        path = _join(_expand("~/Library/Application Support"), app, author)
    else:
        path = _join(_env_or("XDG_DATA_HOME", "~/.local/share"), app, author)
    return _ensure(path) if create else path


def state_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """State directory: kept across sessions but not critical (window geometry, MRU)."""
    plat = platform_name()
    if plat == "windows":
        # subdir of the data root
        path = _join(_env_or("LOCALAPPDATA", r"~\AppData\Local"), app, author) / "State"
    elif plat == "darwin":
        # subdir of the app data root
        path = _join(_expand("~/Library/Application Support"), app, author) / "state"
    else:
        path = _join(_env_or("XDG_STATE_HOME", "~/.local/state"), app, author)
    return _ensure(path) if create else path


def log_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Log directory: application run logs."""
    plat = platform_name()
    if plat == "windows":
        path = _join(_env_or("LOCALAPPDATA", r"~\AppData\Local"), app, author) / "Logs"
    elif plat == "darwin":
        path = _join(_expand("~/Library/Logs"), app, author)
    else:
        path = _join(_env_or("XDG_STATE_HOME", "~/.local/state"), app, author) / "log"
    return _ensure(path) if create else path


def runtime_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Runtime directory: sockets, FIFOs, PIDs, locks (mode 0700 on Unix)."""
    plat = platform_name()
    if plat == "unix":
        rt = os.environ.get("XDG_RUNTIME_DIR")
        if rt and os.path.isabs(rt):
            path = _join(Path(rt), app, author)
        else:
            # the /runtime suffix keeps the fallback from coinciding with temp
            path = _join(Path(tempfile.gettempdir()), app, author) / "runtime"
    elif plat == "darwin":
        # $TMPDIR is already per-user and per-session; /runtime tells it from temp
        path = _join(Path(tempfile.gettempdir()), app, author) / "runtime"
    else:  # windows
        path = _join(_env_or("LOCALAPPDATA", r"~\AppData\Local"), app, author) / "Runtime"

    if create:
        _ensure(path, private=(plat != "windows"))
    return path


def preference_dir(app: str, author: Optional[str] = None, *, create: bool = False) -> Path:
    """Preference directory: ``~/Library/Preferences`` on macOS, else ``config/preference``."""
    if platform_name() == "darwin":
        path = _join(_expand("~/Library/Preferences"), app, author)
    else:
        path = config_dir(app, author) / "preference"
    return _ensure(path) if create else path


# --------------------------------------------------------------------------- #
# structured result + module constants
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class AppPaths:
    cache: Path
    temp: Path
    config: Path
    data: Path
    state: Path
    log: Path
    runtime: Path
    preference: Path

    def __iter__(self):
        return iter((
            ("cache", self.cache),
            ("temp", self.temp),
            ("config", self.config),
            ("data", self.data),
            ("state", self.state),
            ("log", self.log),
            ("runtime", self.runtime),
            ("preference", self.preference),
        ))

    def as_dict(self) -> dict:
        return dict(self)


_current: Optional[AppPaths] = None


def _check_collisions(paths: AppPaths) -> None:
    """Warn when two of the 8 paths are the same directory.

    It should not happen unless the user points two of ``XDG_*_HOME`` / ``APPDATA`` /
    ``LOCALAPPDATA`` at one directory.
    """
    items = list(paths)
    for i, (n1, p1) in enumerate(items):
        for n2, p2 in items[i + 1:]:
            if p1 == p2:
                warnings.warn(
                    f"path conflict: {n1!r} and {n2!r} both point at {p1}; "
                    f"the environment variables are probably misconfigured.",
                    RuntimeWarning,
                    stacklevel=3,
                )


def setup(
    app: str,
    author: Optional[str] = None,
    *,
    create: bool = False,
) -> AppPaths:
    """Initialise the module constants ``CACHE_DIR`` / ``DATA_DIR`` / … and return them.

    :param app: application name (required)
    :param author: author / organisation, used as the parent directory
    :param create: create every directory now (on Unix the runtime dir gets mode 0700)
    """
    global _current

    paths = AppPaths(
        cache=cache_dir(app, author),
        temp=temp_dir(app, author),
        config=config_dir(app, author),
        data=data_dir(app, author),
        state=state_dir(app, author),
        log=log_dir(app, author),
        runtime=runtime_dir(app, author),
        preference=preference_dir(app, author),
    )

    _check_collisions(paths)

    if create:
        seen: set[Path] = set()
        for name, path in paths:
            if path in seen:
                continue
            seen.add(path)
            _ensure(path, private=(name == "runtime" and platform_name() == "unix"))

    _current = paths
    g = globals()
    for name, const in _CONSTANTS.items():
        g[const] = getattr(paths, name)
    return paths


def get_paths() -> AppPaths:
    """The initialised AppPaths; RuntimeError when :func:`setup` was never called."""
    if _current is None:
        raise RuntimeError(
            "platform_path is not initialised; call platform_path.setup(app, author)"
        )
    return _current


def reset() -> None:
    """Drop the module constants and the current state (for tests, or a new app)."""
    global _current
    _current = None
    g = globals()
    for const in _CONSTANT_NAMES:
        g.pop(const, None)


def __getattr__(name: str):
    """PEP 562: a clear error when a constant is read before :func:`setup`."""
    if name in _CONSTANT_NAMES:
        raise RuntimeError(
            f"platform_path.{name} is not initialised; "
            "call platform_path.setup(app, author) first"
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# --------------------------------------------------------------------------- #
# self-test: python -m albuswall.utils.platform_path
# --------------------------------------------------------------------------- #
if __name__ == "__main__":
    print(f"platform = {platform_name()}")

    paths = setup("MyApp", "MyCompany", create=False)
    print("\n[AppPaths]")
    for name, p in paths:
        print(f"  {name:12s}: {p}")

    print("\n[module constants]")
    for const in _CONSTANTS.values():
        print(f"  {const:15s}= {globals()[const]}")

    # pairwise distinctness
    items = list(paths)
    collisions = [
        (n1, n2) for i, (n1, p1) in enumerate(items)
        for n2, p2 in items[i + 1:] if p1 == p2
    ]
    print("\n[path collision check]")
    print("  OK: no two paths coincide" if not collisions else f"  FAIL: {collisions}")

    print("\n[reading before setup raises]")
    reset()
    try:
        # module attribute access, so the PEP 562 hook answers it
        _ = getattr(sys.modules[__name__], "CACHE_DIR")
    except RuntimeError as e:
        print(f"  expected error -> {e}")
