"""GUI control Item 1 (2026-12-21): the gui_status health check
and app census, per ~/workspace/forge-gui-control/RESEARCH_MAP.md.

The contract pinned here:
- session facts come from the environment alone: an explicit
  XDG_SESSION_TYPE wins, Wayland is detected even when DISPLAY
  is also set (the X compatibility layer sets it), X11 falls
  back to DISPLAY, and an empty environment reports honestly;
- the census counts windows and controls off fixture trees
  behind the module's seam: a visible app with real counts, an
  app showing no window, a canvas-like app (a window with
  nothing inside it), and an empty desktop;
- a program running in the session but not on the tree is
  listed with the standard reasons, and a visible app's own
  process is never listed as missing (matched by process id,
  with a plain name match as the fallback);
- a walk past the node cap is marked partial, never presented
  as a complete count;
- no bus is a reported state, not a crash: an unavailable
  source, and a source whose availability check itself raises,
  both produce the honest report, session facts included;
- the tool is registered like the other built-ins: one schema
  with no arguments, read class (the map's Observe class: no
  approval, ever), visible in every mode, described honestly,
  and dispatched by execute_tool;
- the report text carries no em-dash (U33) in any scenario.
"""

import tempfile
import unittest
from unittest import mock

from forge import guicontrol


class FakeNode:
    """The seam's node shape, as data: name, role, pid,
    child_count, child(i)."""

    def __init__(self, name="", role="", pid=None, children=()):
        self.name = name
        self.role = role
        self.pid = pid
        self._children = list(children)

    @property
    def child_count(self):
        return len(self._children)

    def child(self, index):
        return self._children[index]


def _node(name, role, *children, pid=None):
    return FakeNode(name, role, pid, children)


def _form_app():
    """An application with one frame holding a panel of two
    buttons and one text field: 1 window, 4 controls."""
    frame = _node(
        "Main window", "frame",
        _node("", "panel",
              _node("Save", "push button"),
              _node("Cancel", "push button")),
        _node("Name", "text"))
    return _node("Text Editor", "application", frame, pid=4242)


class FakeSource:
    binding_name = "fixture"

    def __init__(self, apps=(), procs=(), ok=True, reason=""):
        self._apps = list(apps)
        self._procs = list(procs)
        self._ok = ok
        self._reason = reason

    def availability(self):
        return self._ok, self._reason

    def applications(self):
        return list(self._apps)

    def session_processes(self):
        return list(self._procs)


class ExplodingSource:
    binding_name = "exploding"

    def availability(self):
        raise RuntimeError("boom")

    def applications(self):
        return []

    def session_processes(self):
        return []


class SessionFactsTests(unittest.TestCase):
    def test_x11_from_session_type(self):
        facts = guicontrol.session_facts(
            {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"})
        self.assertEqual(facts["display_server"], "X11")

    def test_wayland_wins_over_display(self):
        # A Wayland session still sets DISPLAY for its X
        # compatibility layer; the explicit session type rules.
        facts = guicontrol.session_facts(
            {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0",
             "WAYLAND_DISPLAY": "wayland-1"})
        self.assertEqual(facts["display_server"], "Wayland")

    def test_wayland_from_display_variable(self):
        facts = guicontrol.session_facts(
            {"WAYLAND_DISPLAY": "wayland-1"})
        self.assertEqual(facts["display_server"], "Wayland")

    def test_x11_from_display_variable(self):
        facts = guicontrol.session_facts({"DISPLAY": ":0"})
        self.assertEqual(facts["display_server"], "X11")

    def test_unknown_session_reports_honestly(self):
        facts = guicontrol.session_facts({})
        self.assertEqual(facts["display_server"], "not reported")
        self.assertEqual(facts["desktop"], "not reported")

    def test_desktop_names(self):
        facts = guicontrol.session_facts(
            {"XDG_CURRENT_DESKTOP": "X-Cinnamon"})
        self.assertEqual(facts["desktop"], "X-Cinnamon")
        facts = guicontrol.session_facts(
            {"DESKTOP_SESSION": "cinnamon"})
        self.assertEqual(facts["desktop"], "cinnamon")


class CensusTests(unittest.TestCase):
    ENV = {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0",
           "XDG_CURRENT_DESKTOP": "X-Cinnamon"}

    def test_visible_app_counts(self):
        census = guicontrol.app_census(
            FakeSource(apps=[_form_app()]), self.ENV)
        self.assertTrue(census["bus_ok"])
        self.assertEqual(len(census["apps"]), 1)
        app = census["apps"][0]
        self.assertEqual(app["name"], "Text Editor")
        self.assertEqual(app["windows"], 1)
        self.assertEqual(app["controls"], 4)
        self.assertFalse(app["partial"])
        self.assertEqual(app["note"], "")
        text = guicontrol.format_status(census)
        self.assertIn("Text Editor: 1 window(s), 4 control(s)",
                      text)
        self.assertIn("Session: display server X11, "
                      "desktop X-Cinnamon", text)
        self.assertIn("can be observed now", text)

    def test_empty_desktop(self):
        census = guicontrol.app_census(FakeSource(), self.ENV)
        self.assertTrue(census["bus_ok"])
        self.assertEqual(census["apps"], [])
        text = guicontrol.format_status(census)
        self.assertIn("Applications on the accessibility tree: "
                      "none.", text)
        self.assertIn("no application is showing a window", text)

    def test_app_with_no_window(self):
        app = _node("Background Thing", "application", pid=777)
        census = guicontrol.app_census(
            FakeSource(apps=[app]), self.ENV)
        entry = census["apps"][0]
        self.assertEqual(entry["windows"], 0)
        self.assertEqual(entry["controls"], 0)
        self.assertIn("shows no window", entry["note"])

    def test_canvas_like_app_is_named_as_such(self):
        app = _node("Paint Program", "application",
                    _node("Canvas", "frame"), pid=888)
        census = guicontrol.app_census(
            FakeSource(apps=[app]), self.ENV)
        entry = census["apps"][0]
        self.assertEqual(entry["windows"], 1)
        self.assertEqual(entry["controls"], 0)
        self.assertIn("draw their own interface", entry["note"])
        text = guicontrol.format_status(census)
        self.assertIn("canvas apps", text)

    def test_missing_app_listed_with_reasons(self):
        source = FakeSource(
            apps=[_form_app()],
            procs=[(4242, "editor-bin"), (9999, "qtthing")])
        census = guicontrol.app_census(source, self.ENV)
        # The visible app's own process (pid 4242) is matched by
        # id and never reported missing, whatever its name is.
        self.assertEqual(census["missing"], ["qtthing"])
        text = guicontrol.format_status(census)
        self.assertIn("qtthing", text)
        self.assertIn("QT_ACCESSIBILITY=1", text)
        self.assertNotIn("editor-bin", text)

    def test_missing_name_fallback(self):
        # No process ids anywhere: a process whose name plainly
        # matches a visible app's name is not reported missing.
        app = _node("Notes", "application",
                    _node("Main", "frame",
                          _node("OK", "push button")))
        source = FakeSource(apps=[app], procs=[(555, "notes")])
        census = guicontrol.app_census(source, self.ENV)
        self.assertEqual(census["missing"], [])

    def test_walk_past_cap_is_partial(self):
        buttons = [_node(f"Button {i}", "push button")
                   for i in range(20)]
        app = _node("Big Form", "application",
                    _node("Main", "frame", *buttons), pid=111)
        with mock.patch.object(guicontrol, "CENSUS_NODE_CAP", 5):
            census = guicontrol.app_census(
                FakeSource(apps=[app]), self.ENV)
        entry = census["apps"][0]
        self.assertTrue(entry["partial"])
        text = guicontrol.format_status(census)
        self.assertIn("partial", text)

    def test_unavailable_bus_is_a_report_not_a_crash(self):
        source = FakeSource(ok=False,
                            reason="the bus is not there.")
        census = guicontrol.app_census(source, self.ENV)
        self.assertFalse(census["bus_ok"])
        text = guicontrol.format_status(census)
        self.assertIn("Accessibility bus: not available.", text)
        self.assertIn("the bus is not there.", text)
        self.assertIn("Verdict: GUI control cannot observe",
                      text)
        # Session facts still ride along: the report is useful
        # even when the bus is not.
        self.assertIn("display server X11", text)

    def test_exploding_availability_is_a_report_not_a_crash(self):
        census = guicontrol.app_census(ExplodingSource(), self.ENV)
        self.assertFalse(census["bus_ok"])
        self.assertIn("failed before it could ask the bus",
                      census["bus_reason"])

    def test_default_source_reports_instead_of_crashing(self):
        # Whatever this machine has (the sandbox has neither
        # binding), the real entry point returns a report.
        text = guicontrol.gui_status()
        self.assertIn("GUI status", text)
        self.assertIn("Session:", text)
        self.assertIn("Verdict:", text)

    def test_no_em_dash_in_any_report(self):
        scenarios = [
            FakeSource(apps=[_form_app()],
                       procs=[(9999, "qtthing")]),
            FakeSource(),
            FakeSource(ok=False, reason="no bus."),
            FakeSource(apps=[_node("Paint Program", "application",
                                   _node("Canvas", "frame"))]),
        ]
        for source in scenarios:
            text = guicontrol.gui_status(source, self.ENV)
            self.assertNotIn("—", text)


class RegistrationTests(unittest.TestCase):
    def test_schema_shape(self):
        from forge.tools import TOOL_SCHEMAS, BUILTIN_NAMES
        self.assertIn("gui_status", BUILTIN_NAMES)
        schemas = [s for s in TOOL_SCHEMAS
                   if s["function"]["name"] == "gui_status"]
        self.assertEqual(len(schemas), 1)
        params = schemas[0]["function"]["parameters"]
        self.assertEqual(params["properties"], {})
        self.assertNotIn("required", params)

    def test_read_class_means_no_approval(self):
        from forge import permissions as perms_mod
        self.assertEqual(perms_mod.tool_class("gui_status"),
                         "read")
        label, kind = perms_mod.classify_risk("gui_status", "", "")
        self.assertIn("Read-only", label)
        self.assertEqual(kind, "calm")

    def test_visible_and_allowed_in_every_mode(self):
        from forge import permissions as perms_mod
        from forge.tools import BUILTIN_NAMES
        names = list(BUILTIN_NAMES)
        for mode in perms_mod.MODES:
            self.assertIn("gui_status",
                          perms_mod.mode_visible_tools(mode, names),
                          mode)
            allowed, _why = perms_mod.mode_allows(
                mode, "gui_status", {})
            self.assertTrue(allowed, mode)

    def test_describe_surface_covers_the_tool(self):
        from forge.tools import (describe_tool,
                                 describe_tool_short,
                                 validate_tool_args)
        self.assertIsNone(validate_tool_args("gui_status", {}))
        text = describe_tool("gui_status", {}, "/tmp/ws")
        self.assertFalse(text.startswith("Unknown tool request"))
        self.assertEqual(describe_tool_short("gui_status", {}),
                         "accessibility tree census")

    def test_execute_tool_dispatch(self):
        from forge.tools import execute_tool
        source = FakeSource(apps=[_form_app()])
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(guicontrol, "default_source",
                                   lambda: source):
                text = execute_tool("gui_status", {}, td)
        self.assertIn("Text Editor: 1 window(s), 4 control(s)",
                      text)


if __name__ == "__main__":
    unittest.main()
