# AlbusWall - Modular Image Gallery for Hyprland Ricing

**Your wall of memories, frame by frame.**  
*A modular, plugin-driven image gallery for your ricing shots.*

[![Python](https://img.shields.io/badge/python-3.11+-blue.svg)](https://python.org)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Stage](https://img.shields.io/badge/stage-1.2-brightgreen.svg)]()
[![Version](https://img.shields.io/badge/version-1.2.1-lightgrey.svg)]()

> ⚠️ **Early Development Notice**  
> AlbusWall is still in **active development**.  
> The project has just finished a major refactor: the configuration layer (`configue`),
> the hand-rolled framework under `core`/`cli`/`log`, and the whole business layer
> (`repositories` → `service` → `ui`) were rebuilt on the new foundation. A plugin
> system has replaced the old temporary CLI, the built-in UI is replaceable, and the
> core no longer hard-depends on PySide6.  
> Media scanning, import, albums, tags, the grid, the detail view, thumbnails, the
> trash and the **editable settings page** are back on the new architecture; the
> about page and `[configue] include` are still missing.  
> This is a personal spare-time project and my first public Python application. Feedback, issues, and patience are deeply appreciated.

**AlbusWall** is an image gallery designed to showcase **Hyprland ricing setups** with a clean, HIG-inspired interface.  
Under the hood, it is now built as a modular application: the core manages media, metadata, views, and services, while the UI is provided through plugins.

---

## ✨ What Changed in the Refactor

This is not just a cleanup — the architecture is now much more flexible.

- **Temporary CLI replaced**  
  The previous short-lived in-process CLI is gone. Control from outside now goes
  through the IPC endpoint, so the GUI process stays the single owner of the state
  instead of a second process importing the same code. The command surface is a
  plain sub-package (`albuswall.cli`) reached through the same executable:
  `albuswall help` / `python -m albuswall help` (the old `albusctl` script is
  retired).

- **A real framework under `core`**  
  The application is assembled from replaceable parts instead of hard imports:
  - `albuswall.core.container` (`Container`: lazy factories, singletons, dependency graph)
  - `albuswall.core.registry` (`hooks_map`: `boot` / `init` / `loop` / `exit` / … hooks)
  - `albuswall.core.slot` (`SlotRegistry`: application-level replaceable slots)
  - `albuswall.core.runtime` (`Runtime`: exception hooks + main loop + exit codes)
  - `albuswall.core.plugins` (`Plugin`, `PluginManager`, `@plugin`)
  - `albuswall.core.application` (`Application`: lifecycle, slots, hooks)
  - `albuswall.plugin.discovery`
  - `albuswall.utils.aop` (minimal pointcut/advice weaving) and
    `albuswall.utils.registry` (kills the `container.reg` + `lambda` boilerplate)

- **A configuration language of its own**  
  `albuswall.configue` declares, validates and writes every config item:
  `@configclass` declarations, `${...}` interpolation between items and files,
  typed resolvers, and one atomic writer per format. Nothing in the application
  hard-codes a path or a default any more — see
  [Theming](#theming--objectname-inspection) for how far that goes.

- **UI is now replaceable**  
  The built-in UI is implemented as a plugin. The core application no longer forces PySide6 as a hard dependency.  
  Relevant modules:
  - `albuswall.ui.application` (`Application`: the passive Qt `MainLoop` — event loop, exit code, cross-thread delivery)
  - `albuswall.ui.bootstrap` (`setup_ui` / `show_ui`: UI-side boot — language, window, presenters)
  - `albuswall.ui.window` / `albuswall.ui.widgets` (pure views: they only emit intents)
  - `albuswall.ui.model` / `albuswall.ui.delegate` (Qt item models and paint delegates)
  - `albuswall.ui.presenter` (presentation layer: `MainPresenter` orchestrates every presenter's lifecycle and owns the window theme)
  - `albuswall.ui.keymap` (key identities, sequences, registry, Qt binder)
  - `albuswall.ui.setting` (the settings page: passive grid form + editing intents)
  - `albuswall.plugins.builtin_ui`
  - `albuswall.plugins.cli` (the command surface: endpoint + command registry)

- **Most technical debt addressed**  
  The project is now split into clearer layers: `common`, `configue`, `core`, `dto`,
  `infrastructure`, `log`, `plugin`/`plugins`, `repositories`, `service`, `ui`,
  `utils` — and the dependency direction is one-way (a view never imports a
  presenter, a service never imports the command surface; `tests/test_ui/test_layering.py`
  pins the UI edge).

- **Business logic ported back**  
  Grid rendering, albums, tags, the detail view, thumbnails, the importer and the
  asset trash were rebuilt on the new foundation, and the settings page is now
  **editable** (path pickers, key recorders, `Set as default` / `Reset`). What is
  still missing is the about page and `[configue] include` — see the roadmap.

---

## 🧠 Architecture Overview

AlbusWall is designed so the core is independent from any specific UI toolkit.

```text
┌───────────────────────────────────────────────────────────┐
│                    Frontends (plugins)                    │
│  builtin_ui:  views ──► presenters (MainPresenter root)   │
│  cli:         argv ──► local / remote ──► IPC forward     │
└───────────────────────────┬───────────────────────────────┘
                            │ intents / commands
┌───────────────────────────▼───────────────────────────────┐
│    core: Application · Container · Plugins · Slots        │
│          hooks: boot / init / loop / exit                 │
└───────────────────────────┬───────────────────────────────┘
                            │ container keys (the only edge)
┌───────────────────────────▼───────────────────────────────┐
│      service  ──►  repositories  ──►  dto                 │
│  album · asset · source · import · tag · thumbnail · …    │
└───────────────────────────┬───────────────────────────────┘
                            │
┌───────────────────────────▼───────────────────────────────┐
│  infrastructure: SQLite · task pool · triggers · IPC      │
│  configue: declarations → validation → atomic write       │
└───────────────────────────────────────────────────────────┘
```

`entry/main.py` is the composition root: `configue.bootstrap` assembles the config
(two phases — registry, then read), `log.bootstrap` assembles logging,
`plugins` resolves the plugin slot, then `infrastructure` / `repositories` /
`service` register their factories in the `Container` and their hooks in
`hooks_map`. Nothing imports a service directly: a layer reaches another one
through a container key, which is why a whole layer can be swapped as a plugin
without touching its neighbours.

The built-in UI is only one possible frontend. In principle, another Qt UI, GTK UI, TUI, web UI, or headless automation layer can be added as a plugin without rewriting the core.

Inside the built-in UI, views (`ui/window`, `ui/widgets`) only emit intents; the
`albuswall.ui.presenter` package turns those intents into service calls and writes
results back. `MainPresenter` is the single root of that presenter tree — it builds
every child presenter from the dependency container, wires them together, mirrors
the configured window theme, and cascades `start()` / `stop()` to the whole tree.

---

## 🚀 Quick Start

### Arch Linux (AUR)

> **Status:** the AUR package is **not published yet** (`albuswall` does not
> exist on aur.archlinux.org), so `yay -S albuswall` will fail. The recipe is
> **not part of this tree** -- it lives on the release branch; it is described
> here so the packaging layout stays documented. From a checkout that has it:

```bash
git clone https://github.com/Zer0x70e8/albusWall.git
cd albusWall/packaging/aur
makepkg -si                    # needs a tag whose tarball hash is filled in
```

The recipe pulls in `pyside6`, `python-psutil`, `python-pillow` and
`python-apscheduler` (AUR), and installs:

| Path | Content |
|---|---|
| `/usr/bin/albuswall` | the single entry point (GUI, `--headless`, and the CLI) |
| `/usr/share/applications/albuswall.desktop` | desktop entry (menu / launcher) |
| `/usr/share/icons/hicolor/scalable/apps/albuswall.svg` | application icon |

Everything the app needs at runtime (`config/`, `sql/`, `themes/`, `i18n/`,
`icons/`) ships inside the Python package — the app reads it from
`albuswall/resources/`, never from `/usr/share`.

### From source

```bash
git clone https://github.com/Zer0x70e8/albusWall.git
cd albusWall
python -m venv .venv && . .venv/bin/activate
pip install -e .
```

`pip install -e .` needs PySide6, Pillow, psutil and APScheduler, and registers
one console script (`albuswall`). For a throwaway environment you
can also install only what the built-in UI needs:

```bash
pip install PySide6 Pillow psutil apscheduler
```

**Complete install** is the `ui` extra — it is the GUI *and* the `ffmpeg` binary
video thumbnails are extracted with:

```bash
pip install -e ".[ui]"
```

The `ffmpeg` that ships inside the `imageio-ffmpeg` wheel is only a fallback:
a system `ffmpeg` on `PATH` (or `ALBUSWALL_FFMPEG`) is used first. Without any of
them videos simply get no thumbnail — the failure is retried, never recorded as
permanent.

> The core is no longer hard-dependent on PySide6.  
> If you only want to develop or test the core/plugin system, you may not need PySide6 until the built-in UI plugin is loaded.

### Launch the Application

```bash
albuswall                 # installed entry point
python -m albuswall       # same thing, no install required (cd src first)

albuswall help            # the command surface lives on the same executable
albuswall album           # per-domain help, no instance needed
albuswall config list     # remote command: needs a running instance
```

With an editable/not-installed checkout:

```bash
PYTHONPATH=src .venv/bin/python -m albuswall
```

`albuswall` / `python -m albuswall` are one entry point (`albuswall/__main__.py`
holds the dispatcher the console script points at): `entrypoint.should_launch_main()`
decides whether this process becomes the GUI or acts as an IPC client
(`help` / `version` run locally; every domain command such as
`config list` is forwarded to the running instance, or with `--cli`).
There is no `--ui` selector: the UI is a plugin offering main-loop options, and a
frontend is picked by naming one of those options — `[plugin] main_loop` in
`config.ini`, or `--main-loop NAME` on the command line (see below). The
alternative shipped today is the web UI: either `albuswall --main-loop web`, or
the persistent pair `[ui] ui = web` in `ui.ini` + `[plugin] main_loop = web` in
`config.ini` (see *The web UI* under the plugin system).

`--headless` starts the main instance without showing the window: the UI is
assembled exactly as usual (presenter tree, services, shortcuts) and the IPC
endpoint answers — only `show()` is skipped. The `QApplication` is still created,
so on a machine without a display add `QT_QPA_PLATFORM=offscreen`; to run with no
Qt at all, disable the `builtin_ui` plugin instead.

The same switch has an environment form, which is what automation uses:
`ALBUSWALL_HEADLESS=1` (any non-empty value; `0` / `false` / `no` / `off` means
"show anyway"). A pytest run needs neither — the UI gate recognises
`PYTEST_CURRENT_TEST` and never shows a window under test, so the few UI tests
that need a visible one ask for it themselves
(`tests/test_ui/conftest.py::ensure_visible`).

`--main-loop NAME` picks the main loop straight from the command line — it is the
command-line form of `[plugin] main_loop` and it **wins over the config row**, so
switching frontend for one run needs no config edit:

```bash
albuswall --main-loop web          # the FastAPI frontend (needs --extra web)
albuswall --main-loop headless     # no UI, IPC still answers
albuswall --main-loop builtin      # the shipped Qt GUI (the default)
```

It implies a main instance (like `--headless`), refuses to start over a running
instance, and is rejected together with `--cli` (usage error). The option name and
the UI implementation are the same word, so `--main-loop web` also means "FastAPI
comes into this process": `builtin_ui` stands down without importing Qt, and
`--main-loop headless` keeps both frontends out of the process. A name no plugin
registered is not a crash: the option registry logs a WARNING and falls back to
`headless`.

### Run against a copy of your configuration

A main instance normally reads the platform config directory and writes the
database, cache, state and logs into the platform directories. Three switches
move a single run somewhere else (`albuswall/entry/argv.py`; they only apply next to
`--main` / `--headless` / `--main-loop`, so a client command's own `--path`
argument is never mistaken for one):

| Switch | Meaning |
|---|---|
| `--config <file\|dir>` | the main config file: read *and* written there; its directory also becomes the config directory (`ui.ini`, `log_config.ini`, the theme root follow it) |
| `--config-name <name>` | the file name inside that directory (default `config.ini`) |
| `--path <name>=<dir>` | override any of the eight platform directories (`config`, `data`, `cache`, `state`, `log`, `runtime`, `temp`, `preference`), repeatable |

```bash
env -C src uv run -m albuswall --main \
    --config ../test_dir/config.ini --path data=../test_dir/data
```

Two scripts wrap the common case — a sandbox built from **your** configuration,
so a configuration experiment cannot damage the real one:

```bash
scripts/run_test_dir.sh                # just run this: it builds test_dir/ on
                                       # first use, then launches (--headless
                                       # for no window, anything else is passed on)
scripts/setup_test_dir.sh              # re-copy the config into test_dir/
scripts/setup_test_dir.sh --force      # rebuild the whole test_dir/
scripts/rebuild_test_dir_db.py         # rebuild test_dir's databases at the
                                       # current schema, copying the rows over
```

`test_dir/` sits in the repository root (git-ignored): `setup_test_dir.sh` copies
`config.ini` / `ui.ini` / `log_config.ini` + `resource.version` into it — never the
`preference/` theme tree — and creates the eight directories there, `run_test_dir.sh`
launches that copy. It starts with an empty database, and the bundled theme in
`resources/themes/` is used because no user theme is copied.

The launch line spells the sandbox as `../test_dir/...` because the working
directory is `src/` there (`env -C src`); the scripts resolve the same directory
from wherever you invoke them.

Two paths are deliberately outside those eight directories, because the platform
decides them rather than a `[path]` row: the IPC endpoint (a socket/authkey in the
runtime directory — so a sandboxed instance still refuses to start while a real
one is running) and, when `[thumbnail] xdg_enabled` is on, the shared XDG
thumbnail cache.

---

## 🔌 Plugin & UI System

AlbusWall now treats functionality and frontends as plugins.

### Core plugin modules

| Module | Responsibility |
|---|---|
| `core/container.py` | `Container`: lazy factories, singletons, dependency graph, the only edge between layers |
| `core/plugins.py` | `Plugin` protocol, `PluginManager`, `@plugin` registration |
| `core/application.py` | `Application` lifecycle, slot / option resolution, hook dispatch |
| `core/registry.py` | `hooks_map` + `register` / `unregister` (what a plugin appends and rolls back) |
| `core/options.py` | The replaceable items plugins may offer: `main_loop` — a set of factory options (`utils/options.py`), one of which `[plugin] main_loop` picks; the host publishes the winner into the container |
| `core/slot.py` | `SlotRegistry`: host-only application-level slots (`config`, `plugins`) — the ones only the host can set |
| `core/runtime.py` | `Runtime`: exception hooks, main loop, `SystemExit`-based exit |
| `core/main_loop.py` | `MainLoop` protocol (`call_soon` / `run` / `stop`) |
| `plugin/discovery.py` | Finding available plugins (entry points, directories, packages) |
| `plugins/builtin_ui.py` | The default UI as a plugin: offers the `builtin` main-loop option, runs the UI boot |
| `plugins/builtin_web.py` | The web UI as a plugin: offers the `web` main-loop option (`[ui] ui = web` + `[plugin] main_loop` / `--main-loop web`), runs the web boot |
| `plugins/cli.py` | Owns the command surface: registers the IPC endpoint + `CliService` in `setup`, mounts the registry and handler in `start` |
| `ui/application.py` | Qt `MainLoop` (`Application` / `UIApplication`) — passive, no boot |
| `ui/bootstrap.py` | UI boot: `[ui] language` → window → shortcut registry → presenters → container keys (the window is taken from the container, so a derived window replaces it) |
| `web/application.py` | uvicorn `MainLoop` (`WebApplication`) — passive: no boot, no routes |
| `web/bootstrap.py` | Web boot: `[web] host/port` → the FastAPI app → container keys (`web_loop` / `web_app`) |
| `web/server.py` | The FastAPI app over the running main process: page shell + `[web]` mount + one `install()` per domain |
| `web/api/` | The HTTP surface, one domain per module (`albums` / `assets` / `tags` / `sources` / `settings` / `app`); reads hit the service, writes go through `main_loop_service` |
| `web/static/` | The interface: one page shell + CSS / JS / icons (no build step, no framework) |
| `web/conf.py` | The `[web]` section: `host` / `port` / `token` / `trust_loopback` (loopback only by default) |
| `web/auth.py` | Access for other devices: the token (config / `<state>/web_token` / per-run), the ASGI gate on `/api/*`, pairing URLs |
| `web/access_log.py` | Who connected: an ASGI middleware outside the gate — `INFO` per new device, `WARNING` per refusal, `DEBUG` per request (never the token) |
| `ui/window/`, `ui/widgets/` | Pure views (they only emit intent signals) |
| `ui/presenter/` | Presentation layer: `MainPresenter` + one presenter per screen |
| `ui/keymap/` | Key identities, sequences, registry and the Qt `ShortcutBinder` |
| `ui/setting/` | The settings page: passive grid form, search-to-jump, edit intents |

### Why this matters

- The core can run without a GUI.
- The built-in UI can be replaced without changing domain logic.
- New features can be added as plugins.
- Future CLI, headless tools, or alternative frontends are not blocked by the GUI architecture.

### The web UI

The second shipped frontend is a FastAPI app served **by the main process
itself** — no second process, no IPC: request handlers reach the same container
the Qt presenters use. It mirrors the Qt UI screen for screen (title bar with the
album / search / more buttons, the tile grid, and the four overlay pages: albums,
import sources, asset detail, settings), reusing the same design language — the
`main_window.qss` colour table, the Big Capsule sizes and the frosted glass
surfaces are ported to CSS in `web/static/css/`.

Both rows are needed to switch to it — they answer different questions (the UI
implementation vs. the main loop, exactly as with Qt):

```ini
# ui.ini
[ui]
ui = web          # builtin_ui stands down, Qt is not imported at all

# config.ini
[plugin]
main_loop = web   # the host picks the `web` option out of the registry
```

Or skip both files for a single run — the command line names the option and, since
the option name *is* the UI implementation, `--main-loop web` alone brings FastAPI
into the process (Qt is never imported):

```bash
albuswall --main-loop web
```

`[plugin] main_loop` defaults to `builtin`, so writing only `[ui] ui = web` leaves
the registry with no `builtin` candidate and the loop falls back to `headless`; the
log says so and offers both ways to fix it. Install the extra first
(`uv sync --extra web` → `fastapi` + `uvicorn`); without it `builtin_web` stands
down silently, exactly like `builtin_ui` without PySide6.

### Connecting another device

Where it listens comes from `[web]` in the main config. Loopback only by default:

```ini
[web]
host = 127.0.0.1     # 0.0.0.0 = also reachable from the local network
port = 8730
token =              # empty = generated once into <state>/web_token (0600)
trust_loopback = true
```

The rule is one sentence: **a non-loopback address always needs the access token**.
There is no row that turns that off. Loopback (this machine) is trusted by default —
`trust_loopback = false` makes it need the token too, for a shared machine.

To let a phone or another computer in:

1. set `host = 0.0.0.0` and restart. The startup log prints the URLs, token included:

   ```
   web: open http://192.168.1.20:8730/?token=Q2f…     # on the other device
   web: open http://127.0.0.1:8730/                   # this machine
   ```
2. open one of the LAN links on that device. The `?token=` is exchanged for an
   `HttpOnly` cookie (so `<img>` / `<video>` requests carry it automatically) and
   stripped from the address bar; afterwards the device is paired. Without the link
   it sees a login screen and you paste the token there once.

If the other device says `no route to host` or just times out, the **firewall on this
machine** is rejecting the port (a host firewall that allows ICMP but drops inbound
TCP gives exactly that error) — allow TCP 8730, ideally only from your LAN:

```bash
sudo nft insert rule inet filter input ip saddr { 10.0.0.0/8, 192.168.0.0/16 } tcp dport 8730 accept
# persist: put the same line into the input chain of /etc/nftables.conf, then
sudo systemctl reload nftables
```

#### When the firewall stays closed: tunnel over SSH

If the machine's firewall cannot be opened (a `policy drop` input chain that only
allows ICMP + ssh is the common case — ICMP answers make `ping` work while TCP
gives `No route to host`), tunnel the port through ssh instead. Nothing about the
web UI changes: it keeps listening on loopback, and the tunnel lands on that
loopback port.

```text
phone browser → 127.0.0.1:8730 (on the phone)
                  └─ ssh -L ─→ this machine's sshd ─→ 127.0.0.1:8730 (the web UI)
```

Two small scripts do the bookkeeping:

| Script | Runs on | What it does |
|---|---|---|
| `scripts/albuswall-web.sh` | this machine | `start` (runs the web main loop, waits for `/api/health`, prints the tunnel commands) / `status` / `stop` / `tunnel-cmd` / `add-key` |
| `scripts/albuswall-termux.sh` | the phone (Termux) | opens `ssh -N -L 8730:127.0.0.1:8730 <user>@<host>`, waits until the port answers, opens the browser |

A pleasant side effect: through the tunnel the server sees a loopback client, so
**no access token is needed** on the phone (`[web] trust_loopback` default). The
token only matters for a direct connection from another device.

The ssh account is whatever **sshd allows** — `AllowUsers` in `/etc/ssh/sshd_config`
points at one account (here `sshadm`, not the desktop login), and that account
needs the phone's public key:

```bash
# on the phone
ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519    # only if there is no key yet
cat ~/.ssh/id_ed25519.pub

# on this machine, paste the line
scripts/albuswall-web.sh add-key
```

Then, on the phone:

```bash
./albuswall-termux.sh -H 10.27.0.117        # -u sshadm is the default; -p changes the local port
```

The same links are in the UI: **More → Connect a device…** copies them. Scripts can
send `X-AlbusWall-Token: <token>` (or `?token=`), and `POST /api/auth/session` is
the exchange itself. `/api/health` and `/api/auth/*` are the only public `/api`
routes; the page shell and `/static/*` carry no data and stay public (that is where
the login screen comes from).

Tokens: leave `[web] token` empty and it is generated once into `<state>/web_token`
(0600, so it survives restarts); set it to pin your own. The log prints it either
way — that is the pairing channel, on the same trust level as the IPC authkey file.

#### Who connected (the web access log)

`web/access_log.py` is one pure-ASGI middleware wrapped **around** the token gate
(a refusal has to be logged too, and a gate wrapped outside it would never see
those 401s). The gate writes its verdict into `scope["albuswall.auth_note"]`; the
log line reads it — the decision is still made in exactly one place.

| Level | One line per | Example |
|---|---|---|
| `INFO` | **new device** (non-loopback address, once per address per run) | `web.access: a device connected from 192.168.1.20:53124 (user-agent: Mozilla/5.0 (Linux; Android 14) …) [token via cookie]` |
| `WARNING` | refused request (non-loopback, no valid token) | `web.access: refused 192.168.1.20:53124 GET /api/albums -> 401 (auth=denied)` |
| `DEBUG` | every request | `web.access: 192.168.1.20:53124 GET /api/albums -> 200 (12.3 ms, auth=token:cookie)` |

`auth=` is the gate's verdict: `loopback` / `token:header` / `token:cookie` /
`token:query` / `public` (a public path — `/api/health`, `/api/auth/*`, the shell
and `/static/*`) / `denied`. Loopback never counts as a "new device" (same person),
so a browser on this machine only produces `DEBUG` lines.

**The token is never logged** — not the `?token=…` in the query string, not the
header, not the cookie. The request line is `scope["path"]` only (no query string),
and the only headers read are `User-Agent` and `X-Forwarded-For`. The latter is
recorded as a *clue* (it tells you a proxy is in front) and never used for a
decision — the address that matters is `scope["client"]`, the same one
`is_loopback` reads.

The shipped `log_config.ini` sets root to `WARNING` ("a healthy start is silent"),
which would have hidden the `INFO` line, so that file carries one section of its own:

```ini
[logger_albuswall.web.access_log]
level=INFO
handlers=
qualname=albuswall.web.access_log
```

That section has its own level, so `[log] level = DEBUG` does **not** reach it —
for a line per request, change that `level` to `DEBUG` (or drop the section). Older
config directories (seeded before this section existed) are never overwritten, so
`web/bootstrap.py` lifts the logger to `INFO` at startup when it has no level of its
own; it only ever loosens towards `INFO`, never below a level you configured.

#### The HTTP surface

One domain per module under `web/api/` — the same shape `cli/commands/` uses for the
command line, so a new domain is a new file plus one `install()` line:

| Module | Resources |
|---|---|
| `web/api/auth.py` | `GET /api/auth/status` / `POST /api/auth/session` (token → cookie) / `logout` / `GET /api/auth/link` (pairing URLs) |
| `web/api/albums.py` | list / detail / one page of assets (with `?tag=`) / create / rename / delete |
| `web/api/assets.py` | detail (asset + tags + albums + navigation) / thumbnail / original file / favorite / hidden / trash / restore / tags / album membership |
| `web/api/tags.py` | tag search suggestions (`GET /api/tags?q=`) / create-or-reuse a tag (`POST /api/tags`: `path` → `ensure_path`, or `name` + `parent` → `create`) / the whole tree with counts (`GET /api/tags/tree`) / rename (`PATCH`) / delete (`DELETE`, `?cascade=true`; children without it is a `409`) |
| `web/api/sources.py` | import sources: list / detail / create / patch / delete (the flat `IngestSourceForm` field names) |
| `web/api/settings.py` | settings: list / set one value / reset to default / `POST /api/settings/flush` |
| `web/api/app.py` | `POST /api/app/quit` (the web equivalent of closing the Qt window) |

Plus `GET /` (the page shell), `GET /static/…` (CSS / JS / icons) and
`GET /api/health`. `/docs` carries the generated API docs.

A third thing sits in front of them all: `web/auth.py` wraps the app in an ASGI
middleware that answers `401` for any `/api/*` request that arrives without the
access token. It runs before routing, so a new domain module cannot forget it.

Two conventions hold across every module:

* **reads** call the service straight from the request thread (a repository query is
  pure read — the same rule the IPC worker threads follow);
* **writes** always go through `main_loop_service.call` (`web/api.write`). FastAPI
  runs a sync endpoint in a worker thread, while service writes must execute on the
  main-loop thread (it owns `TrackingState`, and `Signal` dispatches synchronously).
  `WebApplication.call_soon` is what makes the hop work: it captures the asyncio
  loop uvicorn runs on and dispatches with `call_soon_threadsafe`.

#### The interface itself

`web/static/` holds the whole UI — no build step, no framework: the browser loads
the page shell and ES modules, and every byte of data comes from `/api/*`.

```text
web/static/
├─ index.html          # 壳：浮动的主页顶栏 / 内容层 / 五个子页 / 菜单 / 对话框
├─ css/theme.css       # 设计令牌 + 通用件（按钮 / 输入 / 卡片 / 胶囊 / 弹出层）
├─ css/app.css         # 主窗口（浮动主页顶栏 / 浮动搜索栏 / 网格 / 子页框与返回按钮）
├─ css/pages.css       # 五个子页各自的版式
├─ js/app.js           # 总装与全部动作（对应 presenter/main.py）
├─ js/api.js           # /api/* 的唯一入口，一个端点一个函数
├─ js/state.js         # 界面状态（普通对象，没有响应式魔法）
├─ js/dom.js           # 造节点 / 格式化 / URL / 防抖
├─ js/ui.js            # toast 与模态框（确认 / 输入）
├─ js/views/*.js       # 视图：titlebar / content / album / tags / detail / source / settings / search
└─ icons/              # 随包图标（从 theme/default/icons 复制，语义一致）
```

The three pages that carry the gallery itself (home / album / detail) share one
floating-bar layout: the bars are *pinned over* the content instead of eating
layout height, and the content reserves a matching blank channel (`padding-top`
on `.content` / `.album-scroll`, the `inset` of `.media-fit`) that is measured at
runtime into CSS variables — so any tile can be scrolled (or a photo panned) out
from under them, without having to stay clear all the time.

| Where | Top bar (floating) | Content | Bottom bar (floating) |
|---|---|---|---|
| home | cover + album name (stacked) · album · spring · search · more | virtual thumbnail grid (Ctrl+wheel / pinch zooms the columns) | — |
| album page | back button, then the action row (spring · new album) | album picker + library views | — |
| detail page | back button + status (index / file / zoom) | the asset, full bleed | tag bar · neighbours strip · actions (favourite / info / albums / trash) |

The grid reads **oldest at the top, newest at the bottom**, and opening an album
lands at the bottom (the cursor sits on the newest asset). The service still pages
the other way round — `GET /api/albums/{uuid}/assets` is `taken_at DESC` — so the
web layer keeps `state.assets` in *display* order and translates server page →
display index in one place (`displayIndex` in `app.js`); page 0 of the server is
exactly the bottom page the first paint needs, so the default view costs no extra
request. The detail page's `←/→` and `index / total` follow the same display order
(`displayNavigation` in `views/detail.js`), so flipping through stays consistent
with what the grid shows.

Keyboard keys follow the Qt defaults: `Esc` closes the current layer, `Alt+A` /
`Alt+T` / `Alt+S` / `Alt+P` open the album / tag / import-source / settings pages,
`F11` goes full screen, `/` opens the search bar, arrows move the grid cursor,
`Enter` opens the detail page, and there `F` / `I` / `D` toggle the favourite, the
info panel and the trash, with `←/→` flipping through the album.

Zooming follows the Qt `MediaViewer` rule for rule (`views/detail.js`, the `ZOOM`
block): `+` / `=` / `-` / `0` are zoom in / out / fit (`detail.zoom_in` / `_out` /
`_fit`), `Ctrl`+wheel zooms around the pointer (a trackpad pinch arrives on the same
path), a plain wheel pans, dragging with the left or middle button pans, and a
double click flips between fit and 1:1. `scale` is a multiplier on *fit* (range
0.05–64) and the pan offset is clamped so at least 25 % of the content stays inside
the viewport — panning out entirely would leave nothing to grab. Switching asset
resets both, and the status row shows the effective scale (`set_zoom`), exactly as
the Qt status bar does.

#### Organising: albums and tags

Everything either UI does to *organise* a library is on the web UI too:

| Operation | Where |
|---|---|
| New / rename / delete an album (its assets stay) | album page (`Alt+A`) → `+` / `Edit` / `Delete` |
| Put an asset in / out of albums | detail page → **Albums** (or `A`) → the checkbox picker |
| New root tag / new child tag | tag page (`Alt+T`) → the page's `+` / the row's `+` |
| Rename a tag | tag page → the row's ✎ (prefilled with the current label) |
| Delete a tag | tag page → the row's ✕ — a tag with children asks first, then cascades |
| Tag / untag an asset | detail page tag bar: the picker lists the whole tree, one click toggles a row on or off (see below) |
| Filter the grid by a tag | tag page → click the tag's name; or `/` search, then pick a suggestion |
| Find assets that have no tags | `/` search bar → the `∅` toggle (adds `untagged:true`), or type `untagged:true` and press Enter |
| Group an album's assets (each group becomes one block) | `/` search bar → the `⧉` toggle (writes `groups:expand`, off writes `groups:flat`); it is a modifier, not a fifth sort — the four orders keep deciding the direction |
| Search videos including hidden ones | `/` search bar → `mime:video/ include-hidden:true` (deleted assets stay excluded) |
| Browse the whole tree (with asset counts) | tag page — tags orphaned by a deleted parent are listed apart |

#### Tagging on the detail page

The other side of this UI is a phone, so the tag bar is built for taps — and the
tree is a **floating panel** over the picture, opened from a button in the bar,
so a closed tree costs the photo nothing:

```text
tag bar (in the bottom strip)     chips  ·  [search] [Tags ▾] [↶ Undo]
                                  chips = the tags on this asset, each with its
                                  own ✕ — the only untag path
floating tree (above the bar)     [Select] [Edit tree]  …count…  ✕
                                  Select: every row is an ADD button
                                          (already-tagged rows are dimmed and
                                          inert) — no checkboxes, no toggles, so
                                          a stray tap can never remove a tag
                                  Edit:   every row carries + (new child) /
                                          ✎ (rename) / ✕ (delete), plus a
                                          "New root tag" row — the tree is edited
                                          right here, no trip to the tag page
```

* branches expand from their caret (the asset's own branches open by
  themselves); rows carry no checkbox at all — an already-tagged row is just
  dimmed and inert, so the only way to untag is the chip's `✕`;
* **`Tags ▾` pops the panel up** and the same button (or the panel's `✕`) puts
  it away; it floats over the picture, so it never shrinks the picture the way an
  in-flow panel did, and the open/closed state is remembered in `localStorage`
  (default: closed). Typing in the search box opens it too — it filters the
  tree;
* the panel is built **once**: switching asset re-renders its rows but keeps the
  same DOM, so the branches you opened, the mode tab and the scroll position
  stay put from one shot to the next;
* the search box filters the flattened tree locally (exact name, then prefix,
  then substring — `parent/child` paths too, hits highlighted). That is the way
  to reach one tag out of hundreds without hunting. A name that is not an exact
  tag gets a *Create “…”* row first (`ensure_path`);
* **`↶ Undo`** walks back through the last 20 tag changes *of this asset*, so a
  wrong tap does not mean hunting the tag down again;
* writes are optimistic (the chip flips instantly) and serialized, so hammering
  the rows cannot let an older response overwrite a newer set;
* keyboard still works as a shortcut: `↑/↓` pick, `Enter` adds, `Backspace` in
  an empty box drops the last chip, `Esc` clears the query.

The tag page (`Alt+T`) is the same tree one page over: the `+` / `✎` / `✕`
actions are always visible (they used to appear on hover only, which a phone
cannot do), rows are sized for a finger, and any branch can be collapsed.

#### Browsing inside the detail page

The strip above the action bar holds the current asset plus `NAV_RADIUS` (12)
neighbours on each side — a window of the album, horizontally scrollable, the
current one centred. When the grid's loaded page does not contain the current
asset any more (an album can have tens of thousands), the window is fetched
around `navigation.index` instead of degrading to three cells.

Three ways to flip: the strip (click a cell), the keyboard (`←/→`), and a
horizontal touch swipe on the picture — a swipe pans the picture instead once it
is zoomed in past fit, the way a phone gallery behaves.

#### When the link is flaky

The phone reaches this process through an SSH tunnel, so a bad Wi-Fi hop shows up as
requests that simply hang (measured on this machine: retransmits, `cwnd` collapsed to
1, a 180 KB response taking tens of seconds). Three things keep the UI usable:

* **every request has a 15 s timeout** (`AbortController`) and a `GET` is retried twice
  with backoff; writes are never retried, so nothing happens twice;
* **a banner** appears when the retries are exhausted — `no answer from the main
  process … Retry` — instead of leaving a half-drawn page; the banner clears itself as
  soon as any request answers again, and `Retry` re-runs the boot or re-reads the
  album. Before that, `loading…` in the title bar and `Loading “All”…` in the grid
  cover the slow path, and a shell-level watchdog (plain inline script, no modules)
  says so on screen if the app has not started after 8 s;
* **the first screen is small**: a page is 60 assets (~66 KB, was 200 → 183 KB) and
  the album cover thumbnail is `spec=small` (~22 KB, was `medium` → 216 KB) — 89 KB in
  total instead of 400 KB before the grid fills in with lazy thumbnails.

#### The home grid: a real scrollbar and a zoom

`/api/albums/{uuid}/assets` reports a `total`, so the grid is a **virtual list
over the whole album**: the canvas (`#grid-canvas`) is as tall as every row of
the album, only the rows in the viewport (plus two on each side) exist as DOM,
and the pages covering them are fetched on demand. A 3000-asset album scrolls
over 3000 rows and dragging the thumb to the middle lands on the middle shot —
the old version sized the scrollbar by whatever happened to be loaded.

Tiles per row zoom the way the Qt `TileView` does it: **Ctrl+wheel** (a trackpad
pinch arrives on the same `wheel` event), in whole steps of 120 units so a
trackpad's tiny deltas cannot jitter the column count, a direction flip
resetting the accumulator, and the tile under the pointer anchoring the zoom
(captured before, restored after). Columns run from 1 to 12, default to whatever
the viewport width suggests at ~150 px per tile, and are remembered in
`localStorage`. On a touch screen the same thing is a **two-finger pinch** on
the grid. The page itself never zooms: `preventDefault()` on the Ctrl+wheel.

Zooming on a touch screen follows the same `MediaViewer` rules as the desktop
path (`views/detail.js`, the `ZOOM` block): **pinch** scales around the midpoint
of the two fingers, **one finger drags** the picture while zoomed, a **double
tap** flips between fit and 1:1, and the pan limit keeps at least 25 % of the
picture inside the viewport. The page itself is not allowed to zoom — the
viewport meta sets `user-scalable=no`, `touchmove` is cancelled while zoomed,
and iOS `gesturestart` is blocked — the whole point is that a pinch grows the
picture, not the page. Videos zoom and pan on exactly the same path: their
element carries `touch-action: none` too, otherwise the browser claims the pinch
for a page zoom before the handler ever sees it.

The tag page mirrors the Qt side's tag bar / `TagEditDialog` / `TagEditorPresenter`:
one `island` card holding a nested list, and structural edits dispatched as intents
to `app.js` (the only module that knows both the views and `/api/*`), exactly as
`views/album.js` does for albums.

Two things stay CLI-only, in both UIs alike: *moving* a tag under another parent
(`tag move`) and *restoring* a soft-deleted tag (`tag restore` — nothing lists
deleted tags, so there is no id to hand it). The import-source page, by contrast, is
web-only in shape but complete: it edits the same `IngestSourceForm` the Qt form
does.

`--headless` means nothing to this frontend (there is no window to hide), and it is
mutually exclusive with the Qt UI — one main loop, one implementation.

### Theming & objectName inspection

The built-in theme lives in `resources/themes/<name>/`:

```text
resources/themes/default/
├─ main_window.qss     # 全量样式表（按 objectName / 类名选择器命中）
└─ icons/              # 主题图标（标题栏按钮 / 收藏角标 / 应用图标 /
                       #           相册页底栏的三个库视图图标）
```

The page bodies of the album / import-source / settings pages share one "island
card" surface (`main_window.qss` §1.13): a 22% light-grey glass with a 16px
radius and a 1px outline, brightened on hover and turned Apple Blue on focus.
Five surfaces use it — `#AlbumAlbumView`, `#AlbumTrashView`, `#ColumnListView`,
`#IngestSourceDetailWidget`, `#SettingSetting` — and nothing else in the window
draws that layer.

Widgets get their `objectName` automatically (`auto_set_object_names`), e.g.
`#TitleBarAlbumButton`, `#AlbumAlbumView`, `#AlbumTrashView`,
`#DetailFavouriteButton`. The style sheet can be inspected against the real
widget tree with the bundled CLI — run it whenever you touch selectors:

```bash
QT_QPA_PLATFORM=offscreen python src/albuswall/ui/utils/qt_objectname_utils.py \
    src/albuswall/ui/window/window.py --style tree      # 整棵控件树
QT_QPA_PLATFORM=offscreen python src/albuswall/ui/utils/qt_objectname_utils.py \
    src/albuswall/ui/window/window.py --style table     # 名字 ↔ 类名
```

`#objectName` selectors in `main_window.qss` must match what that CLI prints —
`tests/test_ui/test_theme_choices.py` guards the theme table and
`tests/test_ui/window/test_settings_render.py` guards the rendered result. Icons
are not referenced from QSS: the theme's `icons/*.svg` are installed
programmatically by `WindowPresenter` (icon-only capsule buttons, text moved into
tooltips), and fall back to plain text buttons when a theme ships no icons.

#### Theme paths are composed by the config resolver

The UI owns **no** path constants: every theme file location is a `${...}`
expression that `albuswall.configue` expands at read time. `[path]` holds the
directories and `[files]` the file names — both in `config.ini` — while `[ui]`
(interface **preferences**: language, theme, the icon expressions) lives in its
own `ui.ini` next to it:

```ini
# config.ini
[path]
theme = ${path:preference}/theme             # user theme root: <theme>/<name>/…
icons = ${path:theme}/${ui:theme}/icons      # icons/ of the *active* theme

[files]
main_window_qss = main_window.qss
app_icon         = albuswall.svg
album_button     = album_button.svg
search_button    = search_button.svg
more_button      = more_button.svg
favorite_icon    = favorite_icon.svg
library_deleted  = library_deleted.svg   # album page bottom bar: trash
library_offline  = library_offline.svg   # … not mounted
library_hidden   = library_hidden.svg    # … hidden by the user
unsupported_media_icon = unsupported_media_icon.svg  # no-preview placeholder
```

```ini
# ui.ini — the [ui] section, and nothing else
[ui]
language    = en_US
theme       = default
style_sheet = ${path:theme}/${ui:theme}/${files:main_window_qss}
album_button = ${path:icons}/${files:album_button}
# … the other icons follow the same shape
```

Why the split, and the one catch:

- **Preferences are user-owned, wiring is not.** Resetting `[ui]` cannot move a
  directory; the two files still live in the same namespace, so they are ordinary
  declarations of one table (same load / flush path, one settings page).
- **`${name}` cannot cross files** (a name resolves in its own file, then in the
  main file). `[path] icons` in `config.ini` needs `${ui:theme}`, so `config.ini`
  keeps a **`[ui] theme` mirror row**: the UI copies the real value into it at
  boot and after every theme switch, in memory only (`UI_MIRROR_ITEMS` /
  `albuswall.ui.presenter.theme.mirror_ui_theme`). It is never written to disk
  and never listed as a setting — edit `ui.ini`.

Consequences worth knowing:

- **One key switches everything.** Writing `[ui] theme` (what
  `MainPresenter.set_theme` persists) invalidates the `${ui:theme}` expansion, so
  the stylesheet *and* every icon path move together — no repathing code in the
  UI.
- **User themes override bundled ones.** Drop
  `<config dir>/preference/theme/<name>/main_window.qss` (and optionally
  `icons/`) and it is used instead of `resources/themes/<name>/`; anything the
  user theme does not provide falls back to the bundled theme (unknown names
  fall back to `default`).
- **Every icon is configurable.** A button/target asks the theme for a *logical
  name* (`album_button`, `search_button`, `more_button`, `favorite_icon`,
  `app_icon`, the three album-page library views: `library_deleted`,
  `library_offline`, `library_hidden`, and the no-preview placeholder
  `unsupported_media_icon`); the file name comes from
  `[files] <same key>`, the directory from `[path] icons`. Rename the file there,
  or point the `[ui]` key at any absolute path. The three library icons are
  resolved by `AlbumPresenter.apply_theme` (re-resolved on every theme switch)
  and land in `ItemRole.Icon` as file paths; a row without one simply shows its
  title.
- **The "no preview" placeholder is appearance-only config.** Where a picture
  would be, an asset with **no** preview (video, audio, document, an image
  format we cannot decode) draws an icon plus a caption instead of an empty
  cell. Both are settings in `[ui]`: `unsupported_media_icon` (default: the
  bundled `unsupported_media_icon.svg`, a crying media file) and
  `unsupported_media_text` (default `{kind}`, replaced by the media kind —
  `image` / `video` / `audio` / `document` / `unknown`). Leave a row empty to
  drop that half, or both to turn the placeholder off. **Whether** something can
  be previewed is *not* configurable: that answer comes from the asset format
  (`albuswall.service.media`), and a cell that merely has no thumbnail yet (or
  whose file is missing) stays blank so "not loaded" and "cannot be previewed"
  never look alike.
- The defaults of the declaration classes (`ThemeConfig`, `Paths`, `Files`) are
  byte-for-byte the shipped `conf.ini` / `ui.ini` expressions, so a config file
  is optional — `tests/test_configue/test_declaration_only.py`
  (`test_the_shipped_template_is_applied_whole`,
  `test_a_missing_entry_falls_back_to_the_shipped_default`) guards the drift.

---

## 🔗 Cross-Process Calls (IPC)

A running AlbusWall instance can be driven from **other processes** — a CLI,
a shell script, a Hyprland keybind, or another app.

The core idea: the GUI process owns the state (SQLite, `SourceService.state`,
Qt models, the task queue). Another process cannot just import the code —
it would get a second, empty copy of that state and race for the same rows.
So the running instance listens on a local endpoint and executes calls **on
its own main thread**.

```bash
albuswall help                    # every registered command, grouped by namespace
albuswall version                 # project version (local: no instance needed)
albuswall config files            # which file each config item lives in
albuswall album list              # namespace form of `album.list`
albuswall album create 旅行 --description="trip shots"
albuswall asset trash <asset_uuid> # positional args + --flags are typed by ast
albuswall task.stats              # task service counters
albuswall thumbnail.request <asset_uuid>
```

`help` and `version` are the only **local** commands: they run in the client
process and need no instance. Everything else (`album.*`, `asset.*`, `config.*`,
`import.*`, `keymap.*`, `source.*`, `tag.*`, `task.*`, `thumbnail.*`, `trash.*`,
`ui.*` — about 80 commands in total) is forwarded to the running instance.

`albuswall` is a `[project.scripts]` entry pointing at the same dispatcher as
`python -m albuswall`, so both spellings work. From a plain source checkout —
no install — run the module through the venv:

```bash
PYTHONPATH=src .venv/bin/python -m albuswall --cli help
```

Every registered command is reachable two ways: the dotted path
(`albuswall source.list`) and the namespace form (`albuswall source list`), which
is the same dispatcher underneath. `albuswall help <command>` prints one
command's parameters.

Exit codes (`albuswall.core.ExitCode`): `0` ok · `1` error (no instance, remote
failure) · `2` config error · `64` usage · `70` software error · `71` OS error ·
`95` not implemented · `130` interrupted.

### Design

| Layer | Module | Responsibility |
|---|---|---|
| Endpoint | `infrastructure/ipc/_endpoints.py` | socket address + token, shared by both sides |
| Protocol | `common/ipc.py` | JSON-RPC style frames, error codes, exceptions |
| Methods | `cli/_service.py` | built-in method table (`help`, `version`) + registry dispatch |
| Commands | `cli/commands/` | one module per domain (`album`, `config`, `source`, …) |
| Machinery | `cli/command/` | `Command` / `Param` schema, registry, dispatcher, `DispatchError` |
| Local | `cli/local/` | commands answered in the client process (`help`, `version`) |
| Remote | `cli/remote/` | name table, verb forms (`config list` → `config.list`), forwarding |
| Errors | `cli/errors.py`, `cli/dispatch_errors.py` | `AppError` families + `ServiceError` → exit-code translation |
| Transport | `infrastructure/ipc/manager.py` | `register_ipc`: accept loop, connections, forwarding |
| Client | `cli/cli.py` | entry: parse → probe → run → render (no GUI imports) |
| Output | `cli/render.py` | aligned tables / `--json` (auto-pretty) / `--compact`, CJK display width, progress lines |
| Progress | `cli/progress.py` | outbound progress reporter — long commands report while they run |
| Jobs | `infrastructure/job/` | background job registry: submit → `job_id` → poll status / progress |

- **Transport is `multiprocessing.connection`**: `AF_UNIX` on POSIX,
  named pipes (`AF_PIPE`) on Windows — one code path, zero dependencies.
  Frames are `send_bytes`/`recv_bytes` JSON, never pickle.
- **Commands never format output themselves**: they return JSON-ready
  structures and `cli/render.py` decides human table vs `--json`, so every
  domain (~80 commands) prints the same way. `--json` is **auto-pretified**:
  a result that is itself a JSON string is decoded and re-indented, and
  `--compact` gives the un-indented variant for scripts.
- **Multi-frame replies (streaming)**: a long command may report progress while
  it runs. The client always sends `stream: true`; the endpoint answers with
  zero or more `{"ok": true, "partial": true, "progress": {label, current,
  total, message}}` frames and then the usual terminal frame. Old clients never
  set `stream` and therefore never see a partial frame, old servers simply send
  none and the client loop ends on the first frame — so `PROTOCOL_VERSION` is
  unchanged. The CLI draws those frames as a **single-line progress bar on
  stderr**, only when stderr is a terminal, and clears it afterwards (stdout
  stays machine-clean for `--json` pipelines). Per-frame timeout, not
  per-command: a command that keeps reporting never trips the 5 s call timeout.
- **Long commands have two entries, one implementation**: *watch it* (streaming,
  above) or *submit and come back later* (jobs). `dedupe.clean` / `trash.empty`
  are the watching form; `dedupe.clean-async` / `trash.empty-async` submit to
  `job_service` and return a `job_id` immediately, then `job status <id>` /
  `job wait <id>` / `job list` answer "where is it now". Both drive the very
  same service call through the same `progress=` hook — only the exit differs
  (IPC partial frames vs. a record you poll). `job wait` blocks server-side and
  rebroadcasts the job's progress as partial frames, so the two entries compose:
  a background job can still show a progress bar while you wait for it.
  Jobs live in memory (last 50 finished) and are not cancellable — Python
  threads have no safe cancellation point, so `job.status` reports `running`
  rather than a fake `cancelled`.
- **Address** lives in `$XDG_RUNTIME_DIR/<author>/<app>/ipc.sock` (`0600`, dir
  `0700`), with `<XDG cache>/<author>/<app>/run-<uid>/ipc.sock` as the fallback when
  `XDG_RUNTIME_DIR` is unusable, or `\\.\pipe\albuswall-<user>` on Windows; the
  `authkey` token sits next to it. Binding the endpoint doubles as a
  **single-instance lock**.
- **Two error families, one exit code**: `cli/errors.py` holds the client
  (`NoInstance`, `RemoteFailed`) and server (`BadRequest`, `UnknownCommand`)
  families, both derived from `core.AppError`; `cli/dispatch_errors.py` maps a
  `ServiceError` to a `DispatchError` carrying the right `code` / `exit_code`, so
  no command has to spell out exit codes itself.
- The endpoint is **assembled by the CLI plugin**: `plugins.cli` calls
  `cli.bootstrap.registry_cli` in `setup` (which calls `register_ipc` and puts
  `CliService` in the container) and mounts the handler in `start`;
  `infrastructure.registry_infrastructure` only registers the *business*
  infrastructure (database, task, trigger, reconciler). Business commands are
  separate modules under `cli/commands/`, assembled into the `cli.command`
  registry.

### Adding a command

```python
from albuswall.cli.command import CommandRegistry
from albuswall.core import Container

from ._params import pos

def setup(registry: CommandRegistry, container: Container) -> None:
    source_service = container.require("source_service")

    @registry.command(
        "source.rescan",
        help_="rescan one import source",
        params=(pos("source_id", help="source id"),),
    )
    def source_rescan(source_id: int) -> dict:
        # runs on the IPC worker thread; keep it short, or hand off to task_service
        source_service.scan(source_id)
        return {"accepted": True}
```

Then add the module to `MODULES` in `cli/commands/__init__.py` — the list is
explicit on purpose, no directory scanning, and `registry.freeze()` in
`cli._service.build_service` turns a missing registration into a startup error
instead of a silent gap. Output is never printed by the command: it returns a
JSON-ready structure and `cli/render.py` decides table vs `--json`.

Long-running commands can report progress without changing their signature:

```python
from albuswall.cli.progress import report

report(label="scanning", total=len(items))       # phase change → one frame
for index, item in enumerate(items, start=1):
    ...
    report(label="scanning", current=index, total=len(items))
```

`report` is a no-op when nobody is listening (GUI, tests, an old client), so it
is safe to call unconditionally; a service that wants to stay CLI-agnostic takes
a `progress=` callable and calls it with the same keywords
(`albuswall.service.shared.notify_progress` is the None-safe wrapper).

Layout:

```text
common/ipc.py                       # frames + error codes
common/enums/ipc.py                 # IpcErrorCode
common/keymap.py                    # ShortcutRecord, the config value type
infrastructure/ipc/_endpoints.py    # address + authkey
infrastructure/ipc/_protocol.py     # frame shape
infrastructure/ipc/manager.py       # register_ipc, server loop
cli/_service.py                     # method → handler (instance side)
cli/commands/                       # one module per domain (album, config, …)
cli/command/                        # Command / Param, registry, dispatcher
cli/local/                          # client-side commands (help, version)
cli/remote/                         # name table + forwarding + error translation
cli/argv.py                         # argv → {"cmd", "args", "kwargs"}
cli/render.py                       # tables / --json output / progress lines
cli/progress.py                     # outbound progress reporter (multi-frame replies)
infrastructure/job/service.py       # background jobs: submit → job_id → status/progress
cli/bootstrap.py                    # registry_cli / mount_cli: container + hooks
cli/cli.py                          # client entry: parse → probe → run → render
tests/test_cli/                     # headless end-to-end tests
```

### Logs

IPC activity follows the usual levels, so the global `[log] level` decides how
much you see:

| Event | Level |
|---|---|
| `IPC server listening / stopped` | INFO |
| connection opened / closed, `req#N <method> ok in X ms` | DEBUG |
| unknown command, bad params, broken frame (i.e. the **caller** is wrong) | WARNING |
| command raised inside the app | ERROR (with traceback) |

Logging is split in two: `log_config.ini` (a `logging.config` structure file) owns
the **shape** — which loggers, handlers and formatters exist and their levels
(shipped: `WARNING`) — while `[log]` in `config.ini` owns the **app intent**: where
that file lives and an optional level override for the `albuswall` logger tree.
The shipped `[log] level` is *empty* on purpose (do not touch the level, let
`log_config.ini` decide), so a healthy start is silent. While working on IPC, set
`level = DEBUG` (or `TRACE`) in `<config dir>/config.ini` — or change the level in
`log_config.ini` directly.

The web access log (`web.access:`) is the one exception to "silent by default":
its logger has its own section at `INFO`, so `a device connected from …` and
`refused …` lines are printed without touching any config — see
[Who connected](#who-connected-the-web-access-log).

No-log quick check instead of reading logs:

```bash
albuswall config status   # which files are loaded, dirty rows, resolved values
```

---

## 📁 Project Layout

```text
src/
└── albuswall/
    ├── __about__.py           # version, authors, supported Python range, file names
    ├── __main__.py            # dispatcher: `albuswall` script + `python -m albuswall`
    ├── entry/                 # the argv → main loop layer
    │   ├── entrypoint.py      # decide: launch GUI / --headless / act as IPC client
    │   ├── argv.py            # --config / --config-name / --path / --main-loop
    │   ├── bootstrap.py       # the entry's own wiring: argv facts → container,
    │   │                      #   process shell (Runtime + log buffer), lifecycle logs, gc
    │   └── main.py            # composition root: the phase 0..6 call sequence
    ├── cli/                   # command surface: client + IPC request handler
    │   ├── cli.py             # client entry: parse → probe → run → render
    │   ├── argv.py            # argv → {"cmd", "args", "kwargs"} (shlex/literal_eval)
    │   ├── render.py          # output: aligned tables / --json / --compact, CJK width, ✓ marks
    │   ├── progress.py        # outbound progress reports (multi-frame replies)
    │   ├── command/           # machinery: Command/Param, registry, dispatcher
    │   ├── commands/          # one module per domain (album, source, config, …)
    │   ├── conf.py            # the `[cli]` section declaration
    │   ├── errors.py          # client / server AppError families
    │   ├── dispatch_errors.py # ServiceError → DispatchError (code + exit_code)
    │   ├── local/ remote/     # local commands / remote names + IPC forwarding
    │   ├── _service.py        # method → handler (instance side)
    │   └── bootstrap.py       # registry_cli(): container keys + lifecycle hooks
    ├── common/                # shared kernel: enums, constants, exceptions,
    │                          # IPC frames, futures, keymap value types
    ├── configue/              # declaration → validation → atomic write
    │   ├── bootstrap.py       # setup_config(): namespaces, [path]/[files], seeding
    │   ├── registry.py        # @configclass declarations + item/file tables
    │   ├── registration.py choices.py
    │   ├── loader.py writer.py# read / write one file at a time
    │   └── resolver/ _reader/ _writer/
    │                          # NOTE: there is no `schema.py` any more -- the
    │                          # enumerable settings tree went away with the
    │                          # configurator rewrite (see docs/PORTING_NOTES.md)
    ├── core/                  # Container, Application, plugins, slots, hooks, runtime
    ├── dto/                   # DTOs split by Command / Query ownership
    │   ├── album/ asset/ tag/ source/ thumbnail/ utils/
    │   └── import_.py task.py trash.py trigger.py sentinel.py
    ├── infrastructure/        # database, ipc, task, trigger, reconcile, platform,
    │                          # cache (seed), fs, lru_cache
    ├── log/                   # logging system (filters, formatters, handlers, cli)
    ├── plugin/                # discovery (entry points / directories / packages)
    ├── plugins/               # built-ins: builtin_ui, cli
    │                          # sample: hello.py.txt (not auto-loaded)
    ├── repositories/          # data access, one module per domain
    │   └── utils/             # visibility, exif, sql helpers, ordering
    ├── resources/             # conf.ini, ui.ini, shortcuts.ini, log_config.ini,
    │                          # sql, themes, i18n (incl. keys.ini), icons
    ├── service/               # business logic, one package per domain
    │   ├── album/ asset/ source/ tag/ thumbnail/ view/ importer/
    │   │                      # source/: command · runtime · state · trash · trigger
    │   ├── config_settings.py # software settings narrowed out of configue
    │   ├── errors.py          # ServiceError tree (mapped by cli/dispatch_errors.py)
    │   └── main_loop_service.py
    ├── ui/                    # the built-in Qt UI
    │   ├── application.py     # Qt MainLoop (passive: no window, no hooks)
    │   ├── bootstrap.py       # setup_ui / show_ui: the UI half of the boot
    │   ├── window/ widgets/   # views: they only emit intent signals
    │   ├── model/ delegate/   # Qt item models (role contract) + paint delegates
    │   ├── presenter/         # one presenter per screen, MainPresenter root
    │   ├── dialog/ anims/ platform/
    │   ├── keymap/            # key identities, bindings, config, Qt key binder
    │   ├── setting/           # settings page: passive grid form, search, edit intents
    │   ├── i18n.py i18n_keys.py languages.py state.py
    │   └── utils/             # objectName inspector, signal adapter, activation keys
    └── utils/                 # aop, registry, hooks, paths, images, time, SQL logging

assets/                        # screenshots and promo images
docs/                          # PORTING_NOTES / SETTINGS_PAGE_PLAN / UI_TODO
prototypes/                    # demo + diagnostics tools (layout dumps, screenshots)
scripts/                       # build_i18n.py (lupdate/lrelease pipeline)
tests/                         # pytest suite (headless: QT_QPA_PLATFORM=offscreen)
├── test_cli/                  # argv / commands / render / IPC end to end
├── test_configue/             # the configurator's own suite
├── test_core/                 # plugin manager, container, hooks
├── test_infrastructure/       # database / ipc / platform pieces
├── test_ui/keymap/            # keymap: sequence / identity / registry / binder
├── test_ui/setting/           # settings page: entries / model / rows / presenter
├── test_ui/window/            # real-window end to end (marked `headless`, skipped)
└── test_ui/widgets/delegate/  # the 12-column grid delegate
```

Tests that actually display a window (`show()` / `activateWindow()` / pixel grabs /
real key or mouse delivery) carry `pytest.mark.headless` and are **skipped by
default**, because they are slow and depend on the display backend. Run them with:

```bash
pytest -m headless                 # only the window tests
pytest tests/test_ui/window        # the full-window end-to-end bucket
pytest --gui-tests                 # the usual selection, window tests included
```

Naming a file / directory on the command line counts as asking for them
(`pytest tests/test_ui/setting`), and `ALBUSWALL_HEADLESS=0` is the same switch as the
application's `--headless` negation.

> Note: the directory name `configue/` follows the current repository layout.

---

## 🧩 Dependencies

- Python ≥ 3.11 (3.11 – 3.14 supported)
- SQLite via the standard library
- Core: standard library + `psutil`, `apscheduler`
- Optional built-in UI: PySide6 (`--extra ui`)
- Optional web UI: FastAPI + uvicorn (`--extra web`), a port of the Qt design
- Image processing: Pillow ≥ 12.3.0

`pyproject.toml` pins the ranges actually tested:

| Package | Constraint | Why |
|---|---|---|
| `psutil` | `>=7.2.2` | load/memory aware concurrency control |
| `apscheduler` | `>=3.10.0` | trash cleanup + scheduled tasks |
| `pillow` | `>=12.3.0` | thumbnails, EXIF, format sniffing |
| `pyside6` | `>=6.11.0` | the built-in UI plugin (`--extra ui`) |
| `fastapi` | `>=0.115.0` | the web UI plugin: the HTTP surface over the main process (`--extra web`) |
| `uvicorn` | `>=0.30.0` | the web UI plugin: the ASGI server that plays the main-loop role |

PySide6 is no longer a mandatory core dependency.  
It is required only when using the built-in PySide6 UI plugin; FastAPI + uvicorn
are required only when using the web UI plugin (both stand down silently when
their dependencies are missing, and the main loop falls back to `headless`).

---

## 📦 Building & Packaging

The project uses [hatchling](https://hatch.pypa.io/) and a `src/` layout, so
`pyproject.toml` is the single source of truth for metadata and entry points.

```bash
python -m build           # wheel + sdist into dist/
```

### Resources

Runtime assets live inside the package (`src/albuswall/resources/`):

```text
resources/
├── config/     conf.ini, ui.ini, log_config.ini, shortcuts.ini   # defaults copied to ~/.config
├── i18n/       albuswall_<lang>.{ts,qm} + keys.ini       # translations
├── icons/      albuswall.svg                             # application / window icon
├── sql/        media_library_schema.sql, cache_schema.sql
└── themes/     default/main_window.qss + icons/
```

`shortcuts.ini` documents the binding format: one line per command, in the
`command.path = [keys, positional_args, keyword_args]` form.

> **Status:** the shipped table is currently **entirely commented out**, so it
> contributes no bindings -- every default key comes from the slot declarations
> in `ui/presenter/shortcuts.py` (see `UI_SLOTS`). Uncomment / add a line under
> `[shortcuts]` to move a command's keys into the file, or write `= []` to
> unbind one. User overrides live in `<user config dir>/shortcuts.ini` and win
> per command path.
>
> The settings page (`Settings -> Global shortcut keys`) edits this same table:
> one row per command, **one key per cell** plus one blank cell for recording a
> new key. Writes go through the registry (`bind_command` + `persist`), so only
> the commands that differ from the default table end up in the user file, and a
> row changed back to its default keys simply drops its override. `[viewer]` and
> `[detail]` rows work the same way (they are ordinary config rows, written by
> the configurator) -- all three key layers are editable from that one page, and
> single keys (`F5`), modifier combos (`Ctrl+N`) and chords (`G, G`) share the
> same recorder.

Translations are generated, not hand-edited: `scripts/build_i18n.py` runs
`pyside6-lupdate` over every module that calls `self.tr(...)`, keeps the existing
translations in each `.ts`, and compiles them to `.qm`. Two channels, because
`lupdate` only extracts **literal** `tr("...")`:

* `.qm` -- every literal UI string (`resources/i18n/albuswall_<lang>.{ts,qm}`);
* `keys.ini` -- the **dynamic** strings that live in data tables (settings
  section titles, settings row status words, metadata field labels). Pure keys
  (`section.ui`, `metadata.file_size`), one `[<lang>]` section per language, read
  by `albuswall.ui.i18n_keys`. A missing key falls back to the source text.

```bash
python scripts/build_i18n.py              # regenerate .ts + .qm under resources/i18n
python scripts/build_i18n.py --check      # CI: stale .ts / unfinished / keys.ini gaps
python scripts/build_i18n.py --new ko_KR  # scaffold a new language
```

`en_US` is the **source** language: its `.ts` is the extraction template and its
`.qm` is empty on purpose (untranslated = source text). `zh_CN` and `ja_JP` ship
0 unfinished entries. Adding a language = one line in
`albuswall/ui/languages.py`, one `--new` run, one `keys.ini` section -- the
`[ui] language` setting picks it up as a new candidate automatically.

They are **not** separate data files: hatchling collects every non-`.py` file
under the package, so `pip install` / the AUR package ship them in
`site-packages/albuswall/resources/` and `albuswall.resources.get()` resolves
them there. Nothing is written back into the package at runtime — user copies
(theme, config, thumbnails) go to the XDG config / cache dirs below the
application identity (`Zer0x70e8/AlbusWall`).

### Where the runtime files live

The eight platform directories are config items (`[path]`), computed by
`infrastructure.platform.paths` — no other layer hard-codes a path. On Linux,
with `<cfg>` = `$XDG_CONFIG_HOME/Zer0x70e8/AlbusWall`:

| Item | Path | Holds |
|---|---|---|
| `${path:config}` | `<cfg>` | `config.ini`, `ui.ini`, `log_config.ini`, `shortcuts.ini` |
| `${path:preference}` | `<cfg>/preference` | user-owned resources — the theme root is `preference/theme/<name>/` |
| `${path:data}` | `$XDG_DATA_HOME/Zer0x70e8/AlbusWall` | the SQLite media library (`[files] db`) |
| `${path:cache}` | `$XDG_CACHE_HOME/Zer0x70e8/AlbusWall` | thumbnails and other rebuildable data, including the cache database (`[files] cache_db`) |
| `${path:state}` | `$XDG_STATE_HOME/Zer0x70e8/AlbusWall` | state that survives a restart (window geometry, MRU) |
| `${path:log}` | `<state>/log` | rotating log files |
| `${path:runtime}` | `$XDG_RUNTIME_DIR/Zer0x70e8/AlbusWall` | IPC socket + `authkey` (falls back to `<cache>/run-<uid>` when `/run` is not writable) |
| `${path:temp}` | `/tmp/Zer0x70e8/AlbusWall` | scratch files |

There are two SQLite databases, and they are two files:

* the **main database** (`${path:data}/${files.db}`) holds user data — sources,
  assets, albums, tags. It is never safe to delete;
* the **cache database** (`${path:cache}/${files.cache_db}`) holds derived data —
  the import candidate queue. Delete it at any time: it is recreated
  (`cache_schema.sql`) on the next start, and the lost rows are just "files not
  imported yet", which the next scan re-queues. It has no foreign keys into the
  main database (a cross-file constraint is not expressible), so deleting it
  can never break the main one.

Each database gets its own connector (`db` / `cache_db` in the container) and
its own repository: `ImportRepository` reads `assets`, `CandidateRepository`
reads and writes `asset_candidate_cache`. The scan composes the two ("is this
path an asset, or already queued?") and the import writes the asset, then the
candidate's final state — two commits into two files, with no cross-database
transaction.

Both databases carry a schema version in `PRAGMA user_version`, and each one is
its **own** number: `SCHEMA_VERSION` for the main database and
`CACHE_SCHEMA_VERSION` for the cache database (`2` and `1` today — see
`infrastructure/database/connector.py`). The packaged `resources/sql/*.sql`
always describes the **current** shape, and opening a file compares its
`user_version` against the number the code expects:

* **equal** — normal start. The idempotent schema script is replayed (it heals
  indexes/triggers someone dropped by hand) without touching the version or
  the metadata;
* **the file is older** — the main database is upgraded by the update scripts in
  `infrastructure/database/migrations/`, one version step at a time. A shape
  that never reached a real database does not get a step of its own: the whole
  round lands in one script, so an upgrade is one transaction and one pair of
  WARNINGs. A migration script is a `.py` file whose **filename is the version
  range** (`v{from}_to_v{to}.py`, optionally `_description`), and it exposes
  `upgrade(conn)`. Each step runs in its own transaction with foreign keys off,
  is verified with `PRAGMA foreign_key_check`, then stamps the new version and
  is recorded in `schema_migrations`; a failing step is rolled back whole and
  raises `MigrationError`. **Every upgrade prints WARNINGs** (one before, one per
  script, one after) — a database file being rewritten is not a debug-level
  event. A missing script raises `MigrationPathError`: the code never guesses a
  version jump;
* **the file is newer** — `SchemaVersionError` and no start. An old build does
  not touch a database a newer build wrote (there is no downgrade path); update
  the program instead.

The cache database is derived data, so it never migrates: on any version
mismatch (older *or* newer) its file is deleted and rebuilt from `cache.sql`
with a WARNING, and the lost rows are just files the next scan re-queues.

`scripts/rebuild_test_dir_db.py` is the escape hatch for the `test_dir/`
sandbox — it rebuilds a database at the current schema while copying the old
rows over, for the case the automatic path refuses (version newer than the
code, or a migration script not written yet).

Besides the version number, both databases keep a `schema_meta` table with the
bookkeeping a version number alone cannot answer: `schema_version`,
`created_at`, `schema_updated_at` and `app_version` (the **program** version
that created or last upgraded the file), plus `schema_migrations` — one row per
upgrade (`from_version`, `to_version`, `script`, `app_version`, `applied_at`).
Those rows are written only when a database is created or actually upgraded,
never by the replayed schema script.

A schema change therefore touches three things together: edit
`resources/sql/*.sql`, bump `SCHEMA_VERSION` (or `CACHE_SCHEMA_VERSION`), and
drop a `v{old}_to_v{new}.py` into `migrations/` — the last one only for the
main database; the cache database gets the bump and the rebuild. A change that
has not shipped yet is folded into the pending script instead of getting a new
version number of its own.

Seeding (`infrastructure.seed`) copies the packaged templates into
`${path:config}` **only when they are missing** — an existing file is never
overwritten — and records the config-resource version in `resource.version`.
Bumping `__config_resource_version__` makes the next start add *new* templates
without touching the user's edits.

### Arch Linux / AUR

> Not shipped in this tree (see the note above); the release branch holds these.

| File | Purpose |
|---|---|
| `packaging/aur/PKGBUILD` | AUR recipe (`pkgname=albuswall`) |
| `packaging/aur/.SRCINFO` | pre-generated metadata for the AUR web UI |
| `packaging/albuswall.desktop` | desktop entry |
| `scripts/aur_release.py` | fills the source checksum + regenerates `.SRCINFO` |

`PKGBUILD` installs the wheel with `python -m installer`, then adds the desktop
entry, the hicolor icon and the MIT license. `build()` needs the `makedepends`
(`python-build`, `python-hatchling`, `python-installer`, `python-wheel`), and
`package()` reads `packaging/albuswall.desktop` from the source tree — so the
recipe has to be built from a checkout or a source tarball, not from a bare
`PKGBUILD` download.

The checksum can only be computed after the release tag exists
(`sha256sums=('SKIP')` in the repository build passes `makepkg`, but is not
acceptable for AUR), so the release order is:

```bash
# 1. bump version, commit, tag, push
git tag -a v1.2.1 -m "AlbusWall 1.2.1" && git push origin v1.2.1

# 2. compute the tag tarball hash and regenerate .SRCINFO
python scripts/aur_release.py            # --tarball <file> to use a local archive
                                         # --check / --srconly for dry runs

# 3. copy PKGBUILD + .SRCINFO into the AUR repo and push
git clone ssh://aur@aur.archlinux.org/albuswall.git
cp packaging/aur/PKGBUILD packaging/aur/.SRCINFO albuswall/ && cd albuswall
git add -A && git commit -m "albuswall 1.2.1" && git push
```

```bash
# regenerate .SRCINFO only, without touching the checksum
cd packaging/aur && makepkg --printsrcinfo > .SRCINFO
```

The AUR push needs an AUR account whose SSH key is registered on
aur.archlinux.org (a GitHub key is not enough) — that key is the last step
before `yay -S albuswall` / `paru -S albuswall` starts working for everybody
else.

---

## 🛠 Development Status & Roadmap

### Completed / Refactored

- [x] Major architecture refactor (`configue`, `core`, the command surface, the UI)
- [x] Plugin system: declaration, discovery, lifecycle, `SlotRegistry`
- [x] Replaceable UI abstraction
- [x] Built-in UI moved into a plugin
- [x] Core no longer hard-depends on PySide6
- [x] Database, repository (`repositories/`), and service (`service/`) layers rebuilt
- [x] Configuration system: declare → validate → `${...}` resolve → atomic write
- [x] Theming / theme switching (`main_window.qss` + presenter-driven icons)
- [x] Image directory scanner and import pipeline
- [x] Thumbnail generation on demand + cache maintenance
- [x] Grid rendering with virtual scrolling (12-column dual-render delegate)
- [x] Single image detail view, zoom, information panel
- [x] Albums (create / rename / reorder / cover / trash) and tag trees
- [x] Asset trash with retention policy and cleanup
- [x] Out-of-process control (`albuswall <domain> <command>` over IPC)
- [x] Editable settings page: every setting, search-to-jump, path pickers, key
      recorders, `Set as default` / `Reset`, undo/redo
- [x] i18n (`zh_CN` / `en_US` / `ja_JP`); generated by `scripts/build_i18n.py`,
      dynamic strings via `resources/i18n/keys.ini`
- [~] Packaging: wheel / sdist here; the Arch recipe is on the release branch

### Restoring / In Progress

- [x] Settings GUI: the settings page lists every setting, searches/jumps, edits
      in place and covers all three key layers (`[shortcuts]`, `[viewer]`,
      `[detail]`)
- [x] Registering the current UI's actions as shortcut slots (config-driven)
- [x] Real key events: application-level `ShortcutBinder` (single keys, modifier combos, chords)
- [ ] About page (the last page that has no view yet)
- [ ] `[shortcuts]` hot reload without a restart
- [ ] Multi-file config includes (`[configue] include`)
- [ ] Publishing to PyPI / AUR

The new architecture is intended to make these features faster to restore and easier to maintain.

---

## 🎯 Planned Features

- Responsive HIG-like grid layout
- Custom title bar and window controls
- QSS stylesheet support and theme switching
- Smooth scrolling and animated labels
- Windows 11 corner radius awareness
- Purpose-built presentation for Hyprland and other WM ricing shots
- Plugin-based UI and feature extensions

---

## 📚 Documentation

| Document | Content |
|---|---|
| `docs/DEDUPE.md` | deduplication: how a duplicate group is found, the `__system__/{duplicate,keep}` tags, the per-source `dedupe_rules`, the “possibly duplicated” library view, and `dedupe.clean` (trash the non-kept members) |
| `docs/TAG_STRUCTURE.md` | the tag model (canonical tree / aliases / bindings), what each operation means structurally, and how to design your own scheme |
| `docs/plugin-author-guide.md` | writing a plugin: `PluginContext`, factory signatures, write paths and rollback |
| `docs/PORTING_NOTES.md` | what the repository / service / UI port changed, and every place where the new framework won over the old one |
| `docs/SETTINGS_PAGE_PLAN.md` | the settings page redesign: measured layout, plan, implementation record |
| `docs/UI_TODO.md` | window layout / interaction audit and the open items |
| `src/albuswall/common/CONVENTIONS.md` | the shared kernel: what belongs in `common/` and what does not |
| `src/albuswall/dto/CONVENTIONS.md` | DTO ownership (Command vs Query) and naming |

Module docstrings carry the rest: each subpackage states its own contract at the
top of its `__init__.py` (e.g. `service/__init__.py` for the wiring, `ui/keymap/__init__.py`
for the shortcut model, `ui/setting/__init__.py` for the settings page).

`prototypes/` holds the dev-only tools behind those documents: `demo/` (standalone
widget demos) and `diagnostics/` (layout dumps, paint traces, offscreen screenshots
written to `./.shots`). They are not imported by the application.

---

## 🤝 Contributing

AlbusWall is a personal learning project, but contributions, issues, and design feedback are welcome.

Useful areas right now:

- Testing the plugin system
- Reviewing the UI protocol abstraction
- Helping restore previous gallery features
- Improving documentation
- Reporting architecture or packaging issues

Please open an issue before starting large changes so the direction can be discussed first.

---

## 👤 About the Author

Zer0x70e8 — a solo developer passionate about Linux ricing, desktop aesthetics, and learning Python GUI development.  
GitHub: [@Zer0x70e8](https://github.com/Zer0x70e8)

---

## 📄 License

MIT — see [LICENSE](LICENSE) for details.

---

*AlbusWall — Your wall of memories, frame by frame.*
