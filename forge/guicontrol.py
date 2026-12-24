"""GUI control, Item 1 (2026-12-21): the health check and app census.

The build map is ~/workspace/forge-gui-control/RESEARCH_MAP.md.
Item 1 is the read-only foundation of the GUI-control layer: a
`gui_status` tool that reports whether the desktop's accessibility
tree (AT-SPI) can be read at all, which applications are on it
(with window and control counts), and which programs are running
in the session without appearing on the tree, with the plain
reasons that can honestly be given. It never clicks, types, moves
the pointer, or changes anything: Observe class, no approval, by
design (the map's section 4).

Design rules this module keeps:

  * The tree is read through a small seam (a "desktop source").
    A source answers three things: whether the bus is available
    (and if not, why, in plain words), the application nodes on
    the tree, and the graphical-session processes it can see.
    A node answers name, role, process id, child count, and
    child(i). Tests drive the census with fixture trees behind
    this seam; the real bindings plug in behind the same seam.
  * Two real bindings are tried, in order: pyatspi (the classic
    binding), then gi.repository.Atspi (GObject introspection).
    Neither being importable, or the bus not answering, is a
    REPORTED state in the status text, never a crash: a PC
    without the bus simply cannot be observed yet, and the tool
    says so in words the model can act on.
  * Counts are capped (CENSUS_NODE_CAP nodes per app,
    CENSUS_DEPTH_CAP deep). A walk that hits a cap or loses the
    tree partway says "partial" on that app's line instead of
    presenting a cut count as the whole truth.
  * An app whose windows contain no controls at all is named as
    what it looks like: an app that draws its own interface
    (a canvas app). The tree cannot see inside those, and the
    census says so instead of reporting "no controls" as if the
    app were empty.
  * Running-but-invisible matching is conservative. A session
    process counts as matched when its process id is one of the
    visible apps' ids; when ids are unavailable the fallback is
    a normalized name match. A process that matches neither is
    listed as running but not on the tree, with the standard
    reasons given as possibilities, never as a diagnosis of that
    one app.
  * Nothing here imports Qt. The census is worker-side data,
    like the file tools' results.
"""

from __future__ import annotations

import os

# Walk caps: a big window can hold thousands of nodes, and the
# census is a health check, not a snapshot (snapshots are Item 2,
# with their own caps). Past a cap the count stops and the app's
# line is marked partial.
CENSUS_NODE_CAP = 4000
CENSUS_DEPTH_CAP = 30
# How many running-but-invisible programs the report names before
# it switches to a count of the rest.
MISSING_REPORT_CAP = 12

WINDOW_ROLES = frozenset(
    {"frame", "window", "dialog", "alert", "file chooser"})

# Session plumbing and shells: processes that live in a graphical
# session without being applications anyone would drive. Matched
# against the process name (comm). Forge's own process and its
# ancestors are excluded separately, by id.
_SESSION_PLUMBING = frozenset({
    "Xorg", "Xwayland", "cinnamon", "cinnamon-session",
    "cinnamon-launcher", "muffin", "gnome-shell", "gnome-session",
    "lightdm", "gdm", "gdm3", "sddm", "dbus-daemon", "dbus-broker",
    "dbus-broker-launch", "at-spi-bus-launcher",
    "at-spi2-registryd", "systemd", "pulseaudio", "pipewire",
    "pipewire-pulse", "wireplumber", "gnome-keyring-daemon",
    "polkitd", "dconf-service", "upowerd", "udisksd",
    "bash", "zsh", "fish", "sh", "dash",
})

_MISSING_REASON = (
    "running, but not on the accessibility tree. The usual "
    "reasons: a Qt app started without accessibility turned on "
    "(Qt apps need QT_ACCESSIBILITY=1 in their environment at "
    "launch, and stay invisible until relaunched with it), a "
    "toolkit that does not publish a tree, or an app that draws "
    "its own interface.")


# ------------------------------------------------------------------
# Session facts (pure: a function of the environment mapping)
# ------------------------------------------------------------------

def session_facts(environ=None) -> dict:
    """Display server and desktop, from the session environment.

    An explicit XDG_SESSION_TYPE wins over the display variables:
    a Wayland session still sets DISPLAY for its X compatibility
    layer, so DISPLAY alone cannot be trusted to mean X11."""
    env = os.environ if environ is None else environ
    stype = str(env.get("XDG_SESSION_TYPE", "") or "").strip().lower()
    if stype == "wayland":
        display = "Wayland"
    elif stype == "x11":
        display = "X11"
    elif env.get("WAYLAND_DISPLAY"):
        display = "Wayland"
    elif env.get("DISPLAY"):
        display = "X11"
    else:
        display = "not reported"
    desktop = (str(env.get("XDG_CURRENT_DESKTOP", "") or "").strip()
               or str(env.get("DESKTOP_SESSION", "") or "").strip()
               or "not reported")
    return {"display_server": display, "desktop": desktop,
            "session_type": stype}


# ------------------------------------------------------------------
# Node access helpers: every read is fail-soft. A node that stops
# answering mid-walk is a partial tree, never an exception in a
# tool result.
# ------------------------------------------------------------------

def _node_name(node) -> str:
    try:
        return str(getattr(node, "name", "") or "")
    except Exception:
        return ""


def _node_role(node) -> str:
    try:
        return str(getattr(node, "role", "") or "").strip().lower()
    except Exception:
        return ""


def _node_pid(node):
    try:
        pid = getattr(node, "pid", None)
        return int(pid) if pid else None
    except Exception:
        return None


def _node_children(node):
    """(children, complete): the node's children as a list.
    complete is False when the tree stopped answering partway,
    so the caller can mark the walk partial."""
    try:
        count = int(getattr(node, "child_count", 0) or 0)
    except Exception:
        return [], False
    out = []
    for i in range(count):
        try:
            child = node.child(i)
        except Exception:
            return out, False
        if child is not None:
            out.append(child)
    return out, True


def _walk_app(node) -> dict:
    """One application's census entry: window and control counts
    plus the honest notes (no window, canvas-like, partial).

    "Windows" are the app's top-level children with a window
    role; when no child carries one (some toolkits publish plain
    containers at the top), every top-level child counts as a
    window. "Controls" counts every node under the app except
    the windows themselves."""
    name = _node_name(node) or "(unnamed application)"
    children, complete = _node_children(node)
    partial = not complete
    windows = [c for c in children if _node_role(c) in WINDOW_ROLES]
    if not windows:
        windows = list(children)
    total = len(children)
    stack = [(c, 1) for c in children]
    while stack:
        current, depth = stack.pop()
        kids, ok = _node_children(current)
        if not ok:
            partial = True
        if depth >= CENSUS_DEPTH_CAP:
            if kids:
                partial = True
            continue
        for kid in kids:
            total += 1
            if total > CENSUS_NODE_CAP:
                partial = True
                stack = []
                break
            stack.append((kid, depth + 1))
    controls = max(0, total - len(windows))
    note = ""
    if not children:
        note = ("it is on the accessibility tree but shows no "
                "window right now.")
    elif total == len(children):
        note = ("its window shows no controls inside it. Apps "
                "that draw their own interface (canvas apps) "
                "look like this: their buttons and fields cannot "
                "be read from the tree.")
    return {"name": name, "pid": _node_pid(node),
            "windows": len(windows), "controls": controls,
            "partial": partial, "note": note}


def _normalized(text: str) -> str:
    return "".join(ch for ch in str(text).lower() if ch.isalnum())


def _missing_apps(source, apps) -> tuple[list, int]:
    """Programs running in the session that the tree does not
    account for: (names, how many more past the report cap).

    Matching is by process id first. The name fallback runs only
    for processes whose id matched nothing AND whose normalized
    name plainly matches a visible app's name (one contains the
    other, at least 3 characters), so an app the binding could
    not give an id for is not reported as missing under its
    process name."""
    try:
        procs = source.session_processes()
    except Exception:
        return [], 0
    if not procs:
        return [], 0
    visible_pids = {a["pid"] for a in apps if a.get("pid")}
    visible_names = {_normalized(a["name"]) for a in apps}
    visible_names.discard("")
    missing = []
    seen = set()
    for pid, pname in procs:
        name = str(pname or "").strip()
        if not name or name in seen:
            continue
        if pid and pid in visible_pids:
            continue
        norm = _normalized(name)
        if norm and any(
                norm == v or (len(norm) >= 3 and len(v) >= 3
                              and (norm in v or v in norm))
                for v in visible_names):
            continue
        seen.add(name)
        missing.append(name)
    missing.sort(key=str.lower)
    overflow = max(0, len(missing) - MISSING_REPORT_CAP)
    return missing[:MISSING_REPORT_CAP], overflow


# ------------------------------------------------------------------
# The census
# ------------------------------------------------------------------

def app_census(source, environ=None) -> dict:
    """The structured census behind gui_status. Never raises:
    every failure mode is data (bus_ok False with a reason, an
    app marked partial), because the tool result must always be
    words the model can act on."""
    facts = session_facts(environ)
    census = {"session": facts, "bus_ok": False, "bus_reason": "",
              "binding": str(getattr(source, "binding_name", "")
                             or ""),
              "apps": [], "missing": [], "missing_overflow": 0}
    try:
        ok, reason = source.availability()
    except Exception:
        ok, reason = False, ("The accessibility check itself "
                             "failed before it could ask the bus.")
    census["bus_ok"] = bool(ok)
    census["bus_reason"] = str(reason or "")
    if not census["bus_ok"]:
        return census
    try:
        nodes = source.applications()
    except Exception:
        census["bus_ok"] = False
        census["bus_reason"] = ("The accessibility bus answered, "
                                "but reading its application list "
                                "failed.")
        return census
    census["apps"] = [_walk_app(n) for n in nodes]
    missing, overflow = _missing_apps(source, census["apps"])
    census["missing"] = missing
    census["missing_overflow"] = overflow
    return census


def _verdict(census) -> str:
    if not census["bus_ok"]:
        return ("Verdict: GUI control cannot observe or drive "
                "any application until the accessibility tree "
                "can be read. Fix the bus problem above first; "
                "no GUI tool will work before that.")
    apps = census["apps"]
    missing = census["missing"]
    if not apps and not missing:
        return ("Verdict: the accessibility bus answers, but no "
                "application is showing a window on it right "
                "now. Open an application and run this check "
                "again.")
    lines = []
    if apps:
        names = ", ".join(a["name"] for a in apps[:6])
        if len(apps) > 6:
            names += f", and {len(apps) - 6} more"
        lines.append(
            f"Verdict: {len(apps)} application(s) can be "
            f"observed now ({names}). This check is read-only: "
            "observing works for these apps, and the tools that "
            "click or type are a later build item, so nothing "
            "can be driven yet.")
    if missing:
        lines.append(
            f"{len(missing) + census['missing_overflow']} "
            "program(s) are running but not on the tree, so "
            "they cannot be observed until the reason on their "
            "line is fixed.")
    return " ".join(lines)


def format_status(census) -> str:
    """The gui_status tool result: plain words, facts first,
    verdict last (the line the model acts on)."""
    facts = census["session"]
    lines = ["GUI status (read-only check: nothing was clicked, "
             "typed, or moved)",
             "",
             f"Session: display server {facts['display_server']}, "
             f"desktop {facts['desktop']}"]
    if facts["display_server"] == "Wayland":
        lines.append(
            "This is a Wayland session: observing through the "
            "accessibility tree works the same, but physical "
            "input (real pointer and keys) is refused on Wayland "
            "in this design. The portal route is a later item.")
    if not census["bus_ok"]:
        lines.append(f"Accessibility bus: not available. "
                     f"{census['bus_reason']}")
        lines.append("")
        lines.append(_verdict(census))
        return "\n".join(lines)
    binding = census["binding"]
    lines.append("Accessibility bus: answering"
                 + (f" (binding: {binding})" if binding else ""))
    lines.append("")
    apps = census["apps"]
    if apps:
        lines.append("Applications on the accessibility tree:")
        for app in apps:
            line = (f"- {app['name']}: {app['windows']} "
                    f"window(s), {app['controls']} control(s)")
            if app["partial"]:
                line += (" (partial: the count stopped early, "
                         "at the walk cap or because the tree "
                         "stopped answering)")
            if app["note"]:
                line += f" Note: {app['note']}"
            lines.append(line)
    else:
        lines.append("Applications on the accessibility tree: "
                     "none.")
    if census["missing"]:
        lines.append("")
        lines.append("Running in this session but not accounted "
                     "for by the tree:")
        for name in census["missing"]:
            lines.append(f"- {name}: {_MISSING_REASON}")
        if census["missing_overflow"]:
            lines.append(f"- and {census['missing_overflow']} "
                         "more, not named here.")
    lines.append("")
    lines.append(_verdict(census))
    return "\n".join(lines)


def gui_status(source=None, environ=None) -> str:
    """The gui_status tool body: census the desktop through the
    given source (the real binding chain by default) and return
    the formatted report."""
    if source is None:
        source = default_source()
    return format_status(app_census(source, environ))


# ------------------------------------------------------------------
# The real desktop sources. Each wraps one binding's objects in
# the seam's node shape (name, role, pid, child_count, child).
# The wrappers are thin and fail-soft for the same reason the
# census helpers are: a dying app must not take the check down.
# ------------------------------------------------------------------

class _PyatspiNode:
    def __init__(self, obj):
        self._obj = obj

    @property
    def name(self):
        try:
            return self._obj.name or ""
        except Exception:
            return ""

    @property
    def role(self):
        try:
            return (self._obj.getRoleName() or "").lower()
        except Exception:
            return ""

    @property
    def pid(self):
        for attr in ("getProcessID", "get_process_id"):
            fn = getattr(self._obj, attr, None)
            if fn is not None:
                try:
                    return int(fn()) or None
                except Exception:
                    return None
        return None

    @property
    def child_count(self):
        try:
            return int(self._obj.childCount or 0)
        except Exception:
            return 0

    def child(self, index):
        try:
            obj = self._obj.getChildAtIndex(index)
        except Exception:
            return None
        return _PyatspiNode(obj) if obj is not None else None


class _PyatspiSource:
    binding_name = "pyatspi"

    def __init__(self, module):
        self._module = module
        self._desktop = None

    def _get_desktop(self):
        if self._desktop is None:
            self._desktop = self._module.Registry.getDesktop(0)
        return self._desktop

    def availability(self):
        try:
            desktop = self._get_desktop()
            int(desktop.childCount)
            return True, ""
        except Exception:
            return False, ("The accessibility bus did not "
                           "answer. The AT-SPI service may not "
                           "be running in this session.")

    def applications(self):
        desktop = self._get_desktop()
        out = []
        for i in range(int(desktop.childCount or 0)):
            obj = desktop.getChildAtIndex(i)
            if obj is not None:
                out.append(_PyatspiNode(obj))
        return out

    def session_processes(self):
        return session_gui_processes()


class _GiNode:
    def __init__(self, obj):
        self._obj = obj

    @property
    def name(self):
        try:
            return self._obj.get_name() or ""
        except Exception:
            return ""

    @property
    def role(self):
        try:
            return (self._obj.get_role_name() or "").lower()
        except Exception:
            return ""

    @property
    def pid(self):
        try:
            return int(self._obj.get_process_id()) or None
        except Exception:
            return None

    @property
    def child_count(self):
        try:
            return int(self._obj.get_child_count() or 0)
        except Exception:
            return 0

    def child(self, index):
        try:
            obj = self._obj.get_child_at_index(index)
        except Exception:
            return None
        return _GiNode(obj) if obj is not None else None


class _GiAtspiSource:
    binding_name = "gi Atspi"

    def __init__(self, atspi):
        self._atspi = atspi
        self._desktop = None

    def _get_desktop(self):
        if self._desktop is None:
            self._desktop = self._atspi.get_desktop(0)
        return self._desktop

    def availability(self):
        try:
            desktop = self._get_desktop()
            int(desktop.get_child_count())
            return True, ""
        except Exception:
            return False, ("The accessibility bus did not "
                           "answer. The AT-SPI service may not "
                           "be running in this session.")

    def applications(self):
        desktop = self._get_desktop()
        out = []
        for i in range(int(desktop.get_child_count() or 0)):
            obj = desktop.get_child_at_index(i)
            if obj is not None:
                out.append(_GiNode(obj))
        return out

    def session_processes(self):
        return session_gui_processes()


class _UnavailableSource:
    """No binding could be imported at all: the honest floor.
    The census reports the bus as unavailable with this reason,
    and the check still returns its session facts."""

    binding_name = ""

    def availability(self):
        return False, ("No accessibility library is available "
                       "to this program (looked for pyatspi, "
                       "then gi Atspi). On the owner's PC the "
                       "pyatspi package or the Atspi "
                       "introspection library provides it.")

    def applications(self):
        return []

    def session_processes(self):
        return []


def default_source():
    """The real source for this machine: pyatspi if it imports,
    else gi Atspi, else the unavailable source. Importing a
    binding never touches the bus; availability() does that."""
    try:
        import pyatspi
        return _PyatspiSource(pyatspi)
    except Exception:
        pass
    try:
        import gi
        gi.require_version("Atspi", "2.0")
        from gi.repository import Atspi
        return _GiAtspiSource(Atspi)
    except Exception:
        pass
    return _UnavailableSource()


# ------------------------------------------------------------------
# The session process scan behind session_processes(): /proc
# only, names and ids only. A process counts as a graphical
# session process when its environment carries a display
# variable. Forge's own process and its ancestors are excluded:
# Forge is the checker, not a census subject.
# ------------------------------------------------------------------

def _own_lineage(proc_dir) -> set:
    pids = set()
    pid = os.getpid()
    for _ in range(64):
        if not pid or pid in pids:
            break
        pids.add(pid)
        try:
            with open(os.path.join(proc_dir, str(pid), "stat"),
                      "rb") as fh:
                data = fh.read()
            # comm sits in parentheses and may itself contain
            # spaces or parens; the parent id is the second field
            # after the closing paren.
            pid = int(data[data.rindex(b")") + 2:].split()[1])
        except Exception:
            break
    return pids


def session_gui_processes(proc_dir="/proc"):
    """(pid, name) pairs for graphical-session processes,
    excluding session plumbing, shells, and Forge's own lineage.
    Fail-soft throughout: an unreadable process is skipped, and
    a missing /proc reads as an empty list."""
    try:
        entries = os.listdir(proc_dir)
    except OSError:
        return []
    own = _own_lineage(proc_dir)
    out = []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid in own:
            continue
        base = os.path.join(proc_dir, entry)
        try:
            with open(os.path.join(base, "environ"), "rb") as fh:
                env = fh.read()
        except OSError:
            continue
        if b"DISPLAY=" not in env and b"WAYLAND_DISPLAY=" not in env:
            continue
        try:
            with open(os.path.join(base, "comm"), "rb") as fh:
                name = fh.read().decode("utf-8", "replace").strip()
        except OSError:
            continue
        if not name or name in _SESSION_PLUMBING:
            continue
        out.append((pid, name))
    return out
