"""On-demand tool groups (surface fix, 2026-12-22; per-task
rework, Joshua's correction, 2026-12-22).

The problem: a fresh Code chat offered all 45 configured tools at
once, 5,231 estimated tokens of schemas against a fit room of
5,244 (SURFACE_FIT_FRACTION of the 8,192 window, over the fresh
system prompt) — 13 tokens of headroom. One more tool and the P0a
budget trim starts holding tools back on a fresh chat, and the
GUI-control family alone needs about ten more tools. Slimming
cannot fix it (the 8K LOAD build measured the structure floor at
~3,100 tokens with every description deleted, and the remaining
descriptions are limits the model needs).

The fix: situational tool families are GROUPS, offered only while
turned on. The file kit and the other every-turn tools stay in
the core offer. One core tool, load_tool_group, is the model's
door: list the groups, turn one on, turn one off.

Per-task, never latched (the rework): a group is on for ONE task
— one AgentWorker turn — and turns off by itself when the task
ends. The first build latched: a loaded group stayed offered on
every later turn and conversation until someone unloaded it, so
tools sat on that nobody was using. Joshua's correction: "We
don't need tools ON — they can be called on when they are
necessary." So a turn starts from the core offer; the model calls
a group on when the work needs it (one cheap call, no approval
dialog — the loader is read-class plumbing, forge/permissions.py;
every tool in the group still faces its own class and approval
when actually called), and the group is gone when the task ends.

State still lives in FILES, never in the transcript (the modpdf
pattern, and the reason the 2026-11-11 Phase 3 design was not
landed then: loaded state derived from the transcript dies in a
history fold, the M5 failure mode). The state is keyed by a
per-turn token the worker owns: one small file per turn under
tool-groups/ in the app data folder, re-read on every prompt
build, so a fold MID-TURN cannot lose a group this turn turned
on. Parallel turns (Mission Control) hold different tokens, so
one turn can neither see nor clear another turn's groups. The
worker clears its own token's file when its turn ends; a crashed
turn's file is garbage a later worker sweeps once it is older
than STALE_TURN_SECONDS.

Group membership and the group list are DATA in this module (the
manifest below) — no per-tool conditionals anywhere else: the
worker and the window both ask this module which schemas an
offer may carry.

Nothing here raises into a turn: a missing or corrupt turn file
reads as "no groups on" (the safe default offer), and a write
failure is reported in the loader tool's result text.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path

# Per-turn state files live in this folder under the app data
# folder, one file per turn token (see new_turn_token).
STATE_DIR_NAME = "tool-groups"

# A turn file older than this is garbage from a turn that ended
# without clearing it (a crash, a kill): the next worker to start
# sweeps it. A day is generous — turns are minutes to hours, and
# a live turn rewrites its file on every load or unload — and
# even if a live file were swept, the cost is one re-load call:
# the model turns the group on again and the turn carries on.
STALE_TURN_SECONDS = 24 * 60 * 60

_TOKEN_SHAPE = re.compile(r"^[0-9a-f]{32}$")

# The manifest: group name -> {"about": one plain line for the
# loader's list output, "tools": the member tool names}. Order is
# the order the list action reports. A tool in no group is core:
# offered whenever the mode and the owner's settings allow it.
# The gui group is the GUI-control family's home: gui_status is
# its first member (Item 1, 2026-12-21) and the Items 2-3 tools
# join it as they are built, at no cost to the default offer.
GROUPS = {
    "browse": {
        "about": "Open and read web pages in the Browse tab, and verify pages in the browser.",
        "tools": ("browse_open", "browse_read", "browse_click",
                  "browse_type", "browse_screenshot",
                  "browse_hand_back", "verify_in_browser"),
    },
    "cloud": {
        "about": "Read, move, and delete files on the owner's cloud storage remotes.",
        "tools": ("cloud_list", "cloud_read", "cloud_download",
                  "cloud_upload", "cloud_delete"),
    },
    "repos": {
        "about": "Search and inspect public GitHub repositories and Hugging Face models.",
        "tools": ("github_search_repos", "github_repo_info",
                  "hf_search_models", "hf_model_info"),
    },
    "debug": {
        "about": "Run a Python file under the debugger and step through it.",
        "tools": ("debug_start", "debug_step", "debug_continue",
                  "debug_inspect", "debug_stop"),
    },
    "extend": {
        "about": "Create and update the Forge's own skills and plugins.",
        "tools": ("create_skill", "create_plugin",
                  "update_skill", "update_plugin"),
    },
    "design": {
        "about": "Drive the Design Shell app for this project.",
        "tools": ("design_shell",),
    },
    "mcp": {
        "about": "List and call tools on configured local MCP servers.",
        "tools": ("mcp_list_tools", "mcp_call"),
    },
    "gui": {
        "about": "See and drive desktop applications through the accessibility tree.",
        "tools": ("gui_status",),
    },
}

# Reverse map, built from the manifest: tool name -> group name.
TOOL_TO_GROUP = {tool: group for group, entry in GROUPS.items()
                 for tool in entry["tools"]}


def default_app_dir() -> Path:
    """The app data folder, resolved the same way forge/vault.py
    and forge/learnings.py resolve it."""
    return (Path.home() / ".local" / "share"
            / "linux-forge-agent-shell")


def new_turn_token() -> str:
    """A fresh per-turn token. The worker mints one when a turn
    begins and owns it for the turn's life: the token keys the
    turn's group state file, so two turns never share state."""
    return uuid.uuid4().hex


def _valid_token(token) -> bool:
    """Tokens are file names: only the shape new_turn_token mints
    is ever a path. Anything else is not a turn and reads as no
    state (and is refused as a write target)."""
    return isinstance(token, str) and bool(_TOKEN_SHAPE.match(token))


def turn_state_path(app_dir, token):
    """The state file for one turn, or None when the token is
    not a token (no turn, or a malformed one)."""
    if not _valid_token(token):
        return None
    return Path(app_dir) / STATE_DIR_NAME / (token + ".json")


def loaded_groups(app_dir, token) -> frozenset:
    """The groups turned on for THIS turn, read from the turn's
    state file FRESH on every call — this is the fold-safety
    property: the offer is re-resolved from disk at every prompt
    build, so no transcript state is involved. Fail-soft: no
    token, a missing file, unreadable JSON, or an unexpected
    shape all read as no groups on, and names that are not
    groups in the manifest are ignored (a group removed by a
    later version must not break the file)."""
    path = turn_state_path(app_dir, token)
    if path is None:
        return frozenset()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()
    raw = data.get("loaded")
    if not isinstance(raw, list):
        return frozenset()
    return frozenset(name for name in raw
                     if isinstance(name, str) and name in GROUPS)


def set_group_loaded(app_dir, token, group: str, on: bool) -> frozenset:
    """Turn one group on or off for one turn and persist the
    turn's set atomically (temp file, then replace — the modpdf
    save pattern, so a crash mid-write never leaves a torn file).
    Only the turn's own file is touched: parallel turns hold
    other tokens and other files. Returns the turn's new set.
    Raises ValueError for a name that is not a group or a token
    that is not a token; OSError from the write propagates so
    the caller can report it honestly."""
    if group not in GROUPS:
        raise ValueError(f"unknown tool group: {group}")
    path = turn_state_path(app_dir, token)
    if path is None:
        raise ValueError("tool group state needs a turn token")
    loaded = set(loaded_groups(app_dir, token))
    if on:
        loaded.add(group)
    else:
        loaded.discard(group)
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"loaded": sorted(loaded)},
                         ensure_ascii=False, indent=1)
    tmp = folder / (path.name + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, path)
    return frozenset(loaded)


def clear_turn(app_dir, token) -> None:
    """End a turn's group state: delete its file, so nothing it
    turned on can outlive the turn. Fail-soft by design — this
    runs in the worker's turn teardown, where raising would mask
    the turn's real outcome; a file that survives is stale
    garbage the sweep collects later."""
    path = turn_state_path(app_dir, token)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def sweep_stale_turns(app_dir, max_age_seconds=STALE_TURN_SECONDS,
                      now=None) -> int:
    """Delete turn files older than max_age_seconds — the state
    of turns that ended without clearing (a crash, a kill).
    Only token-shaped files in the turns folder are touched, and
    only by age: a live turn's file is fresh, so a parallel turn
    is never swept from under itself. Returns how many files
    were removed. Fail-soft: an unreadable folder is zero."""
    folder = Path(app_dir) / STATE_DIR_NAME
    try:
        entries = list(folder.iterdir())
    except OSError:
        return 0
    cutoff = (time.time() if now is None else now) - max_age_seconds
    removed = 0
    for entry in entries:
        name = entry.name
        if not name.endswith(".json") or not _valid_token(name[:-5]):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def filter_schemas(schemas, loaded):
    """The offer filter: drop every schema whose tool belongs to
    a group that is not on. Core tools (in no group) and the
    loader itself always pass. Pure: same inputs, same offer, in
    the configured order."""
    return [s for s in schemas
            if TOOL_TO_GROUP.get(s["function"]["name"]) is None
            or TOOL_TO_GROUP[s["function"]["name"]] in loaded]


def offered_schemas(schemas, app_dir, token=None):
    """filter_schemas with the turn's on-set read from disk —
    the one call the worker and the window make per prompt
    build. No token (no turn in view) means no groups on: the
    core offer."""
    return filter_schemas(schemas, loaded_groups(app_dir, token))


def groups_report(app_dir, token=None, costs=None) -> str:
    """Plain-words list of the groups for the loader's list
    action: each group's state for this turn, what it is for,
    and its tools. costs, when given, maps a group name to its
    estimated schema tokens and is shown as the price of
    turning it on."""
    loaded = loaded_groups(app_dir, token)
    lines = ["Tool groups (a group that is off is not offered):"]
    for name, entry in GROUPS.items():
        state = "on for this task" if name in loaded else "off"
        price = ""
        if costs and costs.get(name):
            price = f", about {costs[name]} tokens while on"
        lines.append(
            f"- {name} ({state}{price}): {entry['about']} "
            f"Tools: {', '.join(entry['tools'])}.")
    lines.append(
        "Turning a group on offers its tools from the next "
        "generation until this task ends; then the group turns "
        "off by itself. Nothing stays on between tasks.")
    return "\n".join(lines)
