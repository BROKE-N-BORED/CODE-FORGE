"""Surface fix (2026-12-22; per-task rework the same day):
on-demand tool groups.

The fresh-chat surface was full (5,231 estimated schema tokens,
13 tokens of headroom against the P0a fit room), so situational
tool families became groups (forge/toolgroups.py): not offered
until turned on through the load_tool_group core tool. The
first build latched — a loaded group stayed offered on every
later turn until manually unloaded — and gated the loader
itself behind an approval. Joshua's correction removed both:
a group is on for ONE task (one worker turn) and off when the
task ends, and the loader is read-class plumbing that never
prompts. These tests pin: the manifest is data and matches the
real surface; the per-turn state files round-trip, stay
isolated per turn token, fail soft, and are swept when stale;
the filter drops groups that are off and nothing else; the
loader tool's execute/describe/validate surface and its read
class; the worker's offer with grouping on and off; the
anti-latch property (a new turn inherits nothing); parallel
turn isolation; and fold safety WITHIN a turn — a group turned
on survives a real history fold because the state came from
the turn's file, not the transcript.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from forge import toolgroups as tg


class _ScriptedClient:
    """Plays a fixed script of assistant responses (the P0a
    tests' double, kept local so this file stands alone) and
    records the schemas each generation was offered."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.schemas_seen = []

    def chat_stream(self, model, messages, options, schemas,
                    keep_alive=None):
        self.calls += 1
        self.schemas_seen.append(list(schemas or []))
        item = self.script.pop(0) if self.script else {"content": "end"}
        if "tool" in item:
            yield {"message": {"content": "", "tool_calls": [
                {"function": {"name": item["tool"],
                              "arguments": item.get("args", {})}}]}}
        else:
            yield {"message": {"content": item["content"],
                               "tool_calls": []}}


def _real_extras():
    """The real Code-mode extra tools (the P0a fixture pattern:
    the 13 window built-ins plus the shipped plugin registry,
    dummy handlers — the offer is what is under test)."""
    from forge.skills import LOAD_SKILL_SCHEMA
    from forge import create_ext as create_mod
    from forge import debugger as debugger_mod
    from forge import knowledge as knowledge_mod
    from forge import designshell_bridge as dsbridge_mod
    from forge import projects as proj
    from forge.plugins import load_plugins, PluginContext
    extra = {}
    builtins = [
        ("load_skill", LOAD_SKILL_SCHEMA, False),
        ("create_skill", create_mod.CREATE_SKILL_SCHEMA, True),
        ("create_plugin", create_mod.CREATE_PLUGIN_SCHEMA, True),
        ("update_skill", create_mod.UPDATE_SKILL_SCHEMA, True),
        ("update_plugin", create_mod.UPDATE_PLUGIN_SCHEMA, True),
        ("debug_start", debugger_mod.DEBUG_START_SCHEMA, True),
        ("debug_step", debugger_mod.DEBUG_STEP_SCHEMA, True),
        ("debug_continue", debugger_mod.DEBUG_CONTINUE_SCHEMA, True),
        ("debug_inspect", debugger_mod.DEBUG_INSPECT_SCHEMA, False),
        ("debug_stop", debugger_mod.DEBUG_STOP_SCHEMA, False),
        ("read_knowledge", knowledge_mod.READ_KNOWLEDGE_SCHEMA, False),
        ("design_shell", dsbridge_mod.DESIGN_SHELL_SCHEMA, True),
        ("read_source", proj.READ_SOURCE_SCHEMA, False),
    ]
    for name, schema, appr in builtins:
        extra[name] = (schema, lambda args: "ok", appr, "test")
    root = Path(__file__).resolve().parent.parent
    pctx = PluginContext(workspace="/tmp",
                         base_url="http://127.0.0.1:11434",
                         config={}, log=None)
    _plugins, registry = load_plugins(root / "plugins", pctx)
    for name, entry in registry.items():
        extra[name] = (entry[0], lambda args: "ok", entry[2],
                       entry[3])
    return extra


def _worker(extra=None, messages=None, app_dir=None, script=None):
    from forge.worker import AgentWorker
    return AgentWorker(
        _ScriptedClient(script or [{"content": "end"}]), "fake",
        messages or [{"role": "user", "content": "go"}],
        {"num_ctx": 8192}, tempfile.mkdtemp(),
        extra_tools=extra or {},
        permissions={"mode": "code", "classes": {}},
        toolgroups_app_dir=app_dir)


def _names(schemas):
    return [s["function"]["name"] for s in schemas]


def _load(worker, group):
    """Turn a group on through the worker's real dispatch seam
    (the path a model call takes), returning the tool result."""
    return worker._dispatch(
        "load_tool_group", {"action": "load", "group": group})


class ToolGroupManifestTests(unittest.TestCase):
    def test_groups_do_not_overlap(self):
        seen = {}
        for group, entry in tg.GROUPS.items():
            for tool in entry["tools"]:
                self.assertNotIn(
                    tool, seen,
                    f"{tool} is in both {seen.get(tool)} and {group}")
                seen[tool] = group

    def test_every_grouped_tool_exists_on_the_real_surface(self):
        from forge.tools import TOOL_SCHEMAS
        surface = {s["function"]["name"] for s in TOOL_SCHEMAS}
        surface |= set(_real_extras())
        for group, entry in tg.GROUPS.items():
            for tool in entry["tools"]:
                self.assertIn(tool, surface,
                              f"{group}:{tool} is not a real tool")

    def test_loader_and_core_tools_are_ungrouped(self):
        self.assertNotIn("load_tool_group", tg.TOOL_TO_GROUP)
        for core in ("read_file", "write_file", "run_command",
                     "load_skill", "check_resources", "run_tester",
                     "read_knowledge", "read_source"):
            self.assertNotIn(core, tg.TOOL_TO_GROUP)

    def test_gui_group_holds_gui_status(self):
        # GUI control Item 1: gui_status is the gui group's first
        # member; the Items 2-3 tools join it as they are built.
        self.assertEqual(tg.TOOL_TO_GROUP.get("gui_status"), "gui")


class ToolGroupStateTests(unittest.TestCase):
    def setUp(self):
        self.app_dir = Path(tempfile.mkdtemp())
        self.token = tg.new_turn_token()

    def test_missing_file_reads_as_nothing_on(self):
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset())
        # No token at all is also "nothing on": the core offer.
        self.assertEqual(tg.loaded_groups(self.app_dir, None),
                         frozenset())

    def test_round_trip_on_and_off(self):
        tg.set_group_loaded(self.app_dir, self.token, "gui", True)
        tg.set_group_loaded(self.app_dir, self.token, "browse", True)
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset({"gui", "browse"}))
        data = json.loads(
            tg.turn_state_path(self.app_dir, self.token)
            .read_text(encoding="utf-8"))
        self.assertEqual(data, {"loaded": ["browse", "gui"]})
        tg.set_group_loaded(self.app_dir, self.token, "gui", False)
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset({"browse"}))

    def test_state_is_per_token(self):
        # Two turns, two files: one's groups are invisible to the
        # other at the state layer already.
        other = tg.new_turn_token()
        tg.set_group_loaded(self.app_dir, self.token, "gui", True)
        self.assertEqual(tg.loaded_groups(self.app_dir, other),
                         frozenset())
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset({"gui"}))

    def test_corrupt_file_reads_as_nothing_on(self):
        path = tg.turn_state_path(self.app_dir, self.token)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset())

    def test_wrong_shape_reads_as_nothing_on(self):
        path = tg.turn_state_path(self.app_dir, self.token)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(["gui"]), encoding="utf-8")
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset())
        path.write_text(json.dumps({"loaded": "gui"}),
                        encoding="utf-8")
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset())

    def test_unknown_names_in_file_are_ignored(self):
        path = tg.turn_state_path(self.app_dir, self.token)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"loaded": ["gui", "no_such_group", 7]}),
            encoding="utf-8")
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset({"gui"}))

    def test_unknown_group_write_raises(self):
        with self.assertRaises(ValueError):
            tg.set_group_loaded(self.app_dir, self.token,
                                "no_such_group", True)

    def test_malformed_token_cannot_write_and_reads_empty(self):
        # A token is a file name: anything not minted by
        # new_turn_token is refused as a write target (no path
        # tricks) and reads as no state.
        for bad in (None, "", "../escape", "zzzz"):
            self.assertEqual(tg.loaded_groups(self.app_dir, bad),
                             frozenset())
            with self.assertRaises(ValueError):
                tg.set_group_loaded(self.app_dir, bad, "gui", True)

    def test_clear_turn_removes_only_its_own_file(self):
        other = tg.new_turn_token()
        tg.set_group_loaded(self.app_dir, self.token, "gui", True)
        tg.set_group_loaded(self.app_dir, other, "browse", True)
        tg.clear_turn(self.app_dir, self.token)
        self.assertEqual(tg.loaded_groups(self.app_dir, self.token),
                         frozenset())
        self.assertFalse(
            tg.turn_state_path(self.app_dir, self.token).exists())
        self.assertEqual(tg.loaded_groups(self.app_dir, other),
                         frozenset({"browse"}))
        # Clearing again (or a malformed token) is a no-op, never
        # an error: teardown must not raise.
        tg.clear_turn(self.app_dir, self.token)
        tg.clear_turn(self.app_dir, None)
        tg.clear_turn(self.app_dir, "../escape")

    def test_sweep_removes_stale_turn_files_only(self):
        stale = tg.new_turn_token()
        fresh = tg.new_turn_token()
        tg.set_group_loaded(self.app_dir, stale, "gui", True)
        tg.set_group_loaded(self.app_dir, fresh, "gui", True)
        folder = self.app_dir / tg.STATE_DIR_NAME
        # A non-token file in the folder is not the sweep's
        # business, however old it is.
        stray = folder / "notes.txt"
        stray.write_text("keep me", encoding="utf-8")
        old = time.time() - tg.STALE_TURN_SECONDS - 60
        os.utime(tg.turn_state_path(self.app_dir, stale),
                 (old, old))
        os.utime(stray, (old, old))
        removed = tg.sweep_stale_turns(self.app_dir)
        self.assertEqual(removed, 1)
        self.assertFalse(
            tg.turn_state_path(self.app_dir, stale).exists())
        self.assertTrue(
            tg.turn_state_path(self.app_dir, fresh).exists())
        self.assertTrue(stray.exists())
        # A missing folder sweeps as zero, never an error.
        self.assertEqual(
            tg.sweep_stale_turns(Path(tempfile.mkdtemp())), 0)


class ToolGroupFilterTests(unittest.TestCase):
    def _surface(self):
        from forge.tools import TOOL_SCHEMAS
        return list(TOOL_SCHEMAS) + [
            entry[0] for entry in _real_extras().values()]

    def test_filter_drops_off_groups_and_keeps_the_rest_in_order(self):
        surface = self._surface()
        offered = tg.filter_schemas(surface, frozenset())
        names = _names(offered)
        # Grouped tools are gone, core and ungrouped extras stay,
        # in the configured order.
        for grouped in ("gui_status", "browse_open", "cloud_list",
                        "debug_start", "design_shell", "mcp_call",
                        "create_skill", "github_repo_info"):
            self.assertNotIn(grouped, names)
        for core in ("read_file", "load_tool_group", "load_skill",
                     "check_resources", "run_tester",
                     "read_knowledge", "read_source"):
            self.assertIn(core, names)
        kept = [n for n in _names(surface) if n in set(names)]
        self.assertEqual(names, kept)

    def test_filter_with_groups_on(self):
        offered = tg.filter_schemas(self._surface(),
                                    frozenset({"gui", "debug"}))
        names = _names(offered)
        self.assertIn("gui_status", names)
        self.assertIn("debug_start", names)
        self.assertNotIn("browse_open", names)

    def test_offered_schemas_reads_the_turns_own_file(self):
        app_dir = Path(tempfile.mkdtemp())
        token = tg.new_turn_token()
        surface = self._surface()
        self.assertNotIn(
            "gui_status",
            _names(tg.offered_schemas(surface, app_dir, token)))
        tg.set_group_loaded(app_dir, token, "gui", True)
        self.assertIn(
            "gui_status",
            _names(tg.offered_schemas(surface, app_dir, token)))
        # Another turn's token, and no token at all, do NOT see
        # this turn's group: the offer is per-turn.
        self.assertNotIn(
            "gui_status",
            _names(tg.offered_schemas(surface, app_dir,
                                      tg.new_turn_token())))
        self.assertNotIn(
            "gui_status",
            _names(tg.offered_schemas(surface, app_dir)))


class LoaderToolTests(unittest.TestCase):
    def setUp(self):
        self.app_dir = Path(tempfile.mkdtemp())
        self.workspace = tempfile.mkdtemp()

    def test_dispatch_load_unload_and_list(self):
        # The loader is driven through the worker's dispatch
        # seam: that is the path a model call takes, and the one
        # that hands over the turn token.
        worker = _worker(app_dir=self.app_dir)
        out = worker._dispatch("load_tool_group",
                               {"action": "list"})
        self.assertIn("gui (off)", out)
        self.assertIn("gui_status", out)
        self.assertIn("Nothing stays on between tasks", out)
        out = _load(worker, "gui")
        self.assertIn("'gui' is on for this task", out)
        self.assertIn("turns off by itself", out)
        self.assertEqual(
            tg.loaded_groups(self.app_dir, worker.toolgroups_token),
            frozenset({"gui"}))
        out = worker._dispatch("load_tool_group",
                               {"action": "list"})
        self.assertIn("gui (on for this task)", out)
        out = _load(worker, "gui")
        self.assertIn("already on for this task", out)
        out = worker._dispatch(
            "load_tool_group", {"action": "unload", "group": "gui"})
        self.assertIn("'gui' is off", out)
        self.assertEqual(
            tg.loaded_groups(self.app_dir, worker.toolgroups_token),
            frozenset())
        out = worker._dispatch(
            "load_tool_group", {"action": "unload", "group": "gui"})
        self.assertIn("was not on", out)

    def test_dispatch_unknown_group_is_a_tool_error(self):
        from forge.tools import ToolError
        worker = _worker(app_dir=self.app_dir)
        with self.assertRaises(ToolError):
            worker._dispatch("load_tool_group",
                             {"action": "load", "group": "nope"})

    def test_direct_call_without_a_turn_cannot_load(self):
        # execute_tool reached with no worker means no turn owns
        # the call: listing still answers (nothing is on), but a
        # load is refused honestly instead of latching state onto
        # nobody's task.
        from forge.tools import execute_tool, ToolError
        out = execute_tool("load_tool_group", {"action": "list"},
                           self.workspace)
        self.assertIn("gui (off)", out)
        with self.assertRaises(ToolError):
            execute_tool("load_tool_group",
                         {"action": "load", "group": "gui"},
                         self.workspace)

    def test_validation_refuses_malformed_calls(self):
        from forge.tools import validate_tool_args
        self.assertIsNone(validate_tool_args(
            "load_tool_group", {"action": "list"}))
        self.assertIsNone(validate_tool_args(
            "load_tool_group", {"action": "load", "group": "gui"}))
        self.assertIn("action", validate_tool_args(
            "load_tool_group", {"action": "explode"}))
        self.assertIn("unknown group", validate_tool_args(
            "load_tool_group", {"action": "load", "group": "nope"}))
        self.assertIn("unknown group", validate_tool_args(
            "load_tool_group", {"action": "load"}))

    def test_describe_covers_the_loader(self):
        from forge.tools import describe_tool, describe_tool_short
        text = describe_tool(
            "load_tool_group", {"action": "load", "group": "gui"},
            self.workspace)
        self.assertIn("'gui'", text)
        self.assertIn("gui_status", text)
        # The per-task truth, and none of the latched wording.
        self.assertIn("this task", text)
        self.assertNotIn("later turns", text)
        self.assertNotIn("conversations", text)
        self.assertEqual(
            describe_tool_short(
                "load_tool_group", {"action": "list"}, ),
            "tool group list")

    def test_loader_is_a_core_schema_with_the_three_actions(self):
        from forge.tools import TOOL_SCHEMAS
        schema = [s for s in TOOL_SCHEMAS
                  if s["function"]["name"] == "load_tool_group"]
        self.assertEqual(len(schema), 1)
        props = schema[0]["function"]["parameters"]["properties"]
        self.assertEqual(props["action"]["enum"],
                         ["list", "load", "unload"])
        # The schema text tells the per-task truth too.
        description = schema[0]["function"]["description"]
        self.assertIn("this task", description)
        self.assertNotIn("Needs approval", description)
        self.assertNotIn("remembered", description)


class LoaderReadClassTests(unittest.TestCase):
    """The rework's second half: the loader is plumbing. Turning
    a group on only widens the offer; every grouped tool still
    faces its own class and approval when called. So the loader
    is read class and no approval path exists for it — verified
    the way gui_status's Observe class was verified in Item 1."""

    def test_loader_is_read_class(self):
        from forge import permissions as perms_mod
        self.assertEqual(perms_mod.tool_class("load_tool_group"),
                         "read")
        label, kind = perms_mod.classify_risk(
            "load_tool_group", "", "")
        self.assertIn("Read-only", label)
        self.assertEqual(kind, "calm")

    def test_loader_visible_and_allowed_in_every_mode(self):
        from forge import permissions as perms_mod
        from forge.tools import BUILTIN_NAMES
        names = list(BUILTIN_NAMES)
        for mode in perms_mod.MODES:
            self.assertIn("load_tool_group",
                          perms_mod.mode_visible_tools(mode, names),
                          mode)
            allowed, _why = perms_mod.mode_allows(
                mode, "load_tool_group", {})
            self.assertTrue(allowed, mode)

    def test_grouped_tools_keep_their_own_classes(self):
        # The loader's class changed; the groups' tools did not
        # move. gui_status stays read (Item 1), and a write-class
        # grouped tool stays write: its own gate is the control.
        from forge import permissions as perms_mod
        self.assertEqual(perms_mod.tool_class("gui_status", {}),
                         "read")
        self.assertEqual(perms_mod.tool_class("cloud_delete", {}),
                         "write")
        self.assertEqual(perms_mod.tool_class("browse_open", {}),
                         "write")


class GroupedWorkerOfferTests(unittest.TestCase):
    def setUp(self):
        self.app_dir = Path(tempfile.mkdtemp())
        self.extra = _real_extras()

    def test_bare_worker_is_unaffected(self):
        # No app dir handed over: grouping is off and the
        # configured surface is exactly the pre-fix one.
        worker = _worker(extra=self.extra)
        names = _names(worker._configured_schemas())
        self.assertIn("gui_status", names)
        self.assertIn("browse_open", names)
        self.assertEqual(len(names), 46)

    def test_groups_off_are_not_offered(self):
        worker = _worker(extra=self.extra, app_dir=self.app_dir)
        names = _names(worker._schemas())
        self.assertEqual(len(names), 17)
        self.assertIn("load_tool_group", names)
        self.assertNotIn("gui_status", names)
        self.assertNotIn("browse_open", names)

    def test_turning_a_group_on_joins_the_offer(self):
        worker = _worker(extra=self.extra, app_dir=self.app_dir)
        _load(worker, "gui")
        names = _names(worker._schemas())
        self.assertIn("gui_status", names)
        self.assertEqual(len(names), 18)

    def test_mid_turn_load_joins_at_the_next_generation(self):
        # The offer is cached per turn by fingerprint; a load
        # rewrites the turn's state file, the fingerprint
        # changes, and the next _schemas() call recomputes — the
        # Plan-gate promotion shape.
        worker = _worker(extra=self.extra, app_dir=self.app_dir)
        self.assertNotIn("gui_status", _names(worker._schemas()))
        _load(worker, "gui")
        self.assertIn("gui_status", _names(worker._schemas()))

    def test_group_off_call_meets_the_backstop(self):
        worker = _worker(extra=self.extra, app_dir=self.app_dir)
        refusal = worker._toolgroup_refusal("gui_status")
        self.assertIsNotNone(refusal)
        self.assertIn("load_tool_group", refusal)
        self.assertIn("gui", refusal)
        self.assertIn("not on for this task", refusal)
        # Core tools pass, and a group on for this turn passes.
        self.assertIsNone(worker._toolgroup_refusal("read_file"))
        _load(worker, "gui")
        self.assertIsNone(worker._toolgroup_refusal("gui_status"))


class AntiLatchTests(unittest.TestCase):
    """The correction itself, named plainly: a group turned on
    in one task is NOT on in the next. The first build latched
    (state in one shared file, offered until manually unloaded);
    these tests are the ones that would have caught it."""

    def setUp(self):
        self.app_dir = Path(tempfile.mkdtemp())
        self.extra = _real_extras()

    def test_a_new_turn_does_not_inherit_the_previous_turns_groups(self):
        # Turn one runs for real: its first generation is offered
        # the core surface, it turns the gui group on, and its
        # second generation is offered gui_status.
        script = [{"tool": "load_tool_group",
                   "args": {"action": "load", "group": "gui"}},
                  {"content": "done"}]
        first = _worker(extra=self.extra, app_dir=self.app_dir,
                        script=script)
        first.approval_needed.connect(
            lambda *a: first.resolve_approval(True))
        first.run()
        seen = [_names(s) for s in first.client.schemas_seen]
        self.assertGreaterEqual(len(seen), 2)
        self.assertNotIn("gui_status", seen[0])
        self.assertIn("gui_status", seen[1])
        # The turn is over: its token is dropped and its state
        # file is gone — off means off, on disk too.
        self.assertIsNone(first.toolgroups_token)
        folder = self.app_dir / tg.STATE_DIR_NAME
        leftovers = list(folder.glob("*.json")) \
            if folder.exists() else []
        self.assertEqual(leftovers, [])
        # Turn two, a new worker on the same app dir, starts
        # from the core offer: nothing inherited.
        second = _worker(extra=self.extra, app_dir=self.app_dir)
        names = _names(second._schemas())
        self.assertEqual(len(names), 17)
        self.assertNotIn("gui_status", names)
        # And the FIRST worker, asked again after its turn,
        # starts over too (a fresh token, an empty file).
        self.assertNotIn("gui_status",
                         _names(first._schemas()))

    def test_a_reused_worker_starts_its_next_turn_clean(self):
        # State a worker picked up outside run() (direct driving,
        # the test bench shape) must not leak into its next real
        # turn either: run() rotates the token and clears the old
        # one's file before the first generation.
        worker = _worker(extra=self.extra, app_dir=self.app_dir)
        _load(worker, "gui")
        old_token = worker.toolgroups_token
        self.assertIn("gui_status", _names(worker._schemas()))
        worker.run()
        self.assertIsNone(worker.toolgroups_token)
        self.assertFalse(
            tg.turn_state_path(self.app_dir, old_token).exists())
        self.assertNotIn("gui_status", _names(worker._schemas()))


class ParallelTurnIsolationTests(unittest.TestCase):
    """Mission Control runs turns concurrently. Tokens keep
    them apart: one turn cannot see another's groups, and one
    turn ending cannot clear another's."""

    def setUp(self):
        self.app_dir = Path(tempfile.mkdtemp())
        self.extra = _real_extras()

    def test_parallel_turns_neither_see_nor_clear_each_other(self):
        first = _worker(extra=self.extra, app_dir=self.app_dir)
        second = _worker(extra=self.extra, app_dir=self.app_dir)
        _load(first, "gui")
        _load(second, "browse")
        self.assertNotEqual(first.toolgroups_token,
                            second.toolgroups_token)
        first_names = _names(first._schemas())
        second_names = _names(second._schemas())
        self.assertIn("gui_status", first_names)
        self.assertNotIn("browse_open", first_names)
        self.assertIn("browse_open", second_names)
        self.assertNotIn("gui_status", second_names)
        # The first turn ends (its teardown): its groups turn
        # off, and the second turn's groups are untouched.
        first._end_toolgroups_turn()
        self.assertNotIn("gui_status", _names(first._schemas()))
        self.assertIn("browse_open", _names(second._schemas()))
        self.assertEqual(
            tg.loaded_groups(self.app_dir, second.toolgroups_token),
            frozenset({"browse"}))

    def test_worker_start_sweeps_stale_turns_and_keeps_live_ones(self):
        # A crashed turn's file, aged past the bound, is swept
        # when a worker starts; a live turn's fresh file is not.
        stale = tg.new_turn_token()
        tg.set_group_loaded(self.app_dir, stale, "gui", True)
        old = time.time() - tg.STALE_TURN_SECONDS - 60
        os.utime(tg.turn_state_path(self.app_dir, stale),
                 (old, old))
        live = _worker(extra=self.extra, app_dir=self.app_dir)
        _load(live, "browse")
        live_file = tg.turn_state_path(self.app_dir,
                                       live.toolgroups_token)
        self.assertTrue(live_file.exists())
        starter = _worker(extra=self.extra, app_dir=self.app_dir)
        starter.run()
        self.assertFalse(
            tg.turn_state_path(self.app_dir, stale).exists())
        self.assertTrue(live_file.exists())
        self.assertIn("browse_open", _names(live._schemas()))


class FoldSafetyTests(unittest.TestCase):
    """The mandatory property, within the turn: a group turned
    on in a turn whose history is then folded is STILL offered
    on the turn's next prompt build, because the on-set came
    from the turn's state file. The transcript losing the load
    call is asserted first — that loss is exactly what killed
    the 2026-11-11 Phase 3 design. The same test pins the other
    edge of the rework: a NEW turn built on that folded history
    does not inherit the group."""

    def test_group_on_survives_a_mid_turn_fold(self):
        from forge import context as ctx
        app_dir = Path(tempfile.mkdtemp())
        extra = _real_extras()
        messages = [{"role": "system", "content": "system prompt"}]
        messages.append({"role": "user",
                         "content": "check the desktop apps"})
        messages.append({
            "role": "assistant", "content": "",
            "tool_calls": [{"function": {
                "name": "load_tool_group",
                "arguments": {"action": "load", "group": "gui"}}}]})
        messages.append({"role": "tool", "name": "load_tool_group",
                         "content": "Tool group 'gui' is on for "
                                    "this task."})
        messages.append({"role": "assistant",
                         "content": "The group is on."})
        for i in range(6):
            messages.append({"role": "user",
                             "content": f"follow-up {i}"})
            messages.append({"role": "assistant",
                             "content": f"answer {i}"})
        # The turn itself: a worker on this history turns the
        # gui group on through its dispatch seam, as the model
        # did in the exchange above.
        worker = _worker(extra=extra, messages=messages,
                         app_dir=app_dir)
        _load(worker, "gui")
        self.assertIn("gui_status", _names(worker._schemas()))
        # The real fold: plan and apply with the tree's own code.
        plan = ctx.plan_fold(messages, 8192, force=True)
        self.assertIsNotNone(plan)
        folded, count = ctx.apply_fold(
            messages, plan, "Earlier work, summarized.")
        self.assertIsNotNone(folded)
        self.assertGreater(count, 0)
        # The transcript really did lose the load call.
        blob = json.dumps(folded)
        self.assertNotIn("load_tool_group", blob)
        # The SAME turn, now carrying the folded history, still
        # offers the group: the state came from its file. The
        # assertion runs through _configured_schemas — the
        # per-prompt-build resolution that re-reads the file —
        # not the fingerprint cache, so the file read itself is
        # what is proven.
        worker.messages = folded
        self.assertIn("gui_status",
                      _names(worker._configured_schemas()))
        # A NEW turn built on the folded history does not — the
        # file was the old turn's, and it is not this turn's.
        other = _worker(extra=extra, messages=folded,
                        app_dir=app_dir)
        self.assertNotIn("gui_status",
                         _names(other._configured_schemas()))


if __name__ == "__main__":
    unittest.main()
