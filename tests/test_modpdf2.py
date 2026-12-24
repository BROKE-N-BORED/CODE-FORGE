"""Modular PDF branch 2 (2026-11-21): project-scoped modules.

The contract pinned here:
- the scaffold is generated from a project's real design plan
  and task list: Soul traces to the plan's Goal, Rules to its
  Out of scope / Assumptions / Success criteria, Design
  Philosophy to the design document's Look & feel, Memory to
  the plan's Steps — and a second run never overwrites an
  existing doc;
- with no plan text there is nothing real to generate from, so
  no docs appear (no boilerplate);
- a project's modules load when that project is open, and ONLY
  then: never in another project, never in a project-less chat;
- inside one shared budget slice, a project module beats a
  global module on an exact tie;
- editing a doc source refreshes its PDF view and the
  extraction cache follows the new bytes;
- record_project_memory appends to the memory source and the
  refreshed view is what the next turn loads;
- a project without the scaffold behaves exactly as before;
- creation seeds Project Memory from the project's own record;
- the Customize Modules tab shows the open project's modules
  in their own group, and a toggle there writes the PROJECT
  manifest, never the global one.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from forge import modpdf
from forge import projects as proj

APP_ROOT = Path(__file__).resolve().parent.parent
BUNDLED_DIR = APP_ROOT / "bundled_modules"

PLAN = """# Plan: Stall inventory tool

## Goal
A small inventory tool for a market stall: track stock counts
and print plain text labels. The zebrafishgoal marker.

## Contents
Overview text.

## Steps
1. Build the stock file store
2. Add the label printer
3. Write the day close flow

## Risks
Power loss mid-day.

## Assumptions
The owner is the only user. The octopusassumption marker.

## Success criteria
Totals reconcile with the stock file at day close.

## Out of scope
No online sync. No barcode scanning. The penguinscope marker.
"""

PLAN_B = """# Plan: Recipe box

## Goal
A recipe box for the kitchen wall tablet. The flamingogoal
marker.

## Steps
1. Sketch the card layout
2. Build the card store

## Out of scope
No accounts. No sharing.
"""

DESIGN = """# Design

## What it is
A one-window tool.

## Look & feel
Plain and calm: one window, big type, no decoration. The
amberlook marker.
"""


def _ensure_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class ProjectCase(unittest.TestCase):
    """A temp app dir plus two real scaffolded project folders."""

    def setUp(self):
        _ensure_app()
        self.temp = tempfile.TemporaryDirectory()
        base = Path(self.temp.name)
        self.app_dir = base / "app"
        self.app_dir.mkdir(parents=True)
        self.proj_a = base / "stalltool"
        self.proj_b = base / "recipebox"
        for root in (self.proj_a, self.proj_b):
            root.mkdir(parents=True)
            proj.ensure_project(root)

    def tearDown(self):
        self.temp.cleanup()

    def scaffold_a(self):
        return modpdf.generate_project_scaffold(
            self.proj_a, plan_text=PLAN, design_text=DESIGN,
            project_name="stalltool")

    def docs(self, root):
        return modpdf.project_docs_dir(root)


class ScaffoldTests(ProjectCase):

    def test_scaffold_traces_to_the_plan(self):
        created, problems = self.scaffold_a()
        self.assertEqual(problems, [])
        self.assertEqual(
            created, ["soul", "rules", "design-philosophy",
                      "memory"])
        docs = self.docs(self.proj_a)
        soul = (docs / "soul.md").read_text(encoding="utf-8")
        self.assertIn("zebrafishgoal", soul)
        rules = (docs / "rules.md").read_text(encoding="utf-8")
        self.assertIn("penguinscope", rules)
        self.assertIn("octopusassumption", rules)
        self.assertIn("Totals reconcile", rules)
        philosophy = (docs / "design-philosophy.md").read_text(
            encoding="utf-8")
        self.assertIn("amberlook", philosophy)
        memory = (docs / "memory.md").read_text(encoding="utf-8")
        self.assertIn("- [ ] Build the stock file store", memory)
        self.assertIn("- [ ] Write the day close flow", memory)
        self.assertIn("zebrafishgoal", memory)
        # The manifest registered all four as project modules.
        entries, probs = modpdf.load_manifest(
            modpdf.project_area(self.proj_a))
        self.assertEqual(probs, [])
        by_id = {e["id"]: e for e in entries}
        for entry_id in ("project-soul", "project-memory",
                         "project-rules",
                         "project-design-philosophy"):
            self.assertIn(entry_id, by_id)
            self.assertEqual(by_id[entry_id]["source"], "project")

    def test_scaffold_never_overwrites_an_existing_doc(self):
        self.scaffold_a()
        soul_path = self.docs(self.proj_a) / "soul.md"
        soul_path.write_text("# Project Soul: stalltool\n\n"
                             "Purpose: the owner rewrote this.\n",
                             encoding="utf-8")
        created, _problems = self.scaffold_a()
        self.assertEqual(created, [])
        self.assertIn("the owner rewrote this",
                      soul_path.read_text(encoding="utf-8"))

    def test_no_plan_no_scaffold(self):
        created, problems = modpdf.generate_project_scaffold(
            self.proj_a, project_name="stalltool")
        self.assertEqual(created, [])
        self.assertEqual(problems, [])
        docs = self.docs(self.proj_a)
        self.assertFalse(docs.exists() and any(docs.iterdir()))


class LoadingAndIsolationTests(ProjectCase):

    def test_project_module_loads_when_its_project_is_open(self):
        self.scaffold_a()
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user",
              "content": "what is the purpose and goal here"}],
            8192, project_root=self.proj_a)
        self.assertIn("Project Soul", pack["loaded"])
        self.assertIn("zebrafishgoal", pack["text"])

    def test_never_loads_in_another_project(self):
        self.scaffold_a()
        modpdf.generate_project_scaffold(
            self.proj_b, plan_text=PLAN_B, project_name="recipebox")
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user",
              "content": "what is the purpose and goal here"}],
            8192, project_root=self.proj_b)
        # Titles are the same in every project by design, so
        # isolation is proven by content: A's markers stay out,
        # B's own soul DOES load in project B.
        self.assertNotIn("zebrafishgoal", pack["text"])
        self.assertIn("flamingogoal", pack["text"])
        self.assertIn("Project Soul", pack["loaded"])

    def test_never_loads_without_a_project(self):
        self.scaffold_a()
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user",
              "content": "what is the purpose and goal here"}],
            8192)
        self.assertNotIn("Project Soul", pack["loaded"])
        self.assertNotIn("zebrafishgoal", pack["text"])
        self.assertEqual(
            [t for t, _r in pack["skipped"]
             if t.startswith("Project")], [])


class TieBreakTests(ProjectCase):

    def test_project_beats_global_on_a_tie_inside_one_budget(self):
        body = ("The tiebreak body text is shared by both modules "
                "so their sizes match apart from the title line. "
                "It talks about calibration and careful measuring "
                "in the workshop.")
        from forge import converting
        src = Path(self.temp.name) / "tie.md"
        src.write_text("# Tiebreak global\n\n" + body,
                       encoding="utf-8")
        pdf = Path(self.temp.name) / "tie.pdf"
        converting._md_to_pdf(src, pdf)
        global_entry = modpdf.add_user_module(
            self.app_dir, pdf, title="Tiebreak global", about="",
            keywords=["tiebreak"], modes=["code"])
        # The project's twin: a source file whose name carries
        # the same keyword, modes "all" (a mode match in code),
        # the same single keyword hit, the same body.
        sources = (modpdf.project_area(self.proj_a) / "sources")
        sources.mkdir(parents=True, exist_ok=True)
        (sources / "tiebreak-notes.md").write_text(
            "# Tiebreak notes\n\n" + body, encoding="utf-8")
        modpdf.refresh_project_modules(self.proj_a)
        p_entries, _p = modpdf.load_manifest(
            modpdf.project_area(self.proj_a))
        project_entry = next(
            e for e in p_entries
            if e["id"] == "project-src-tiebreak-notes")
        from forge import context as context_mod

        def segment_cost(root, entry):
            got = modpdf.extract_module(root, entry)
            return context_mod.estimate_text(
                f"## {entry['title']}\n{got['text'].strip()}")

        cost_g = segment_cost(self.app_dir, global_entry)
        cost_p = segment_cost(
            modpdf.project_area(self.proj_a), project_entry)
        # A slice that fits the project module but not both:
        # the shared slice is cost_p + cost_g - 3 tokens (the
        # budget fraction is a fifth of the window).
        num_ctx = (cost_p + cost_g - 3) * 5
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "tiebreak question"}],
            num_ctx, project_root=self.proj_a)
        self.assertIn(project_entry["title"], pack["loaded"])
        self.assertNotIn("Tiebreak global", pack["loaded"])
        self.assertTrue(
            dict(pack["skipped"])["Tiebreak global"].startswith(
                "needs about"))


class RefreshTests(ProjectCase):

    def test_source_edit_refreshes_pdf_and_cache(self):
        self.scaffold_a()
        area = modpdf.project_area(self.proj_a)
        entries, _p = modpdf.load_manifest(area)
        rules = next(e for e in entries
                     if e["id"] == "project-rules")
        first = modpdf.extract_module(area, rules)
        self.assertIn("penguinscope", first["text"])
        hash_before = rules["source_hash"]
        cache_before = {f.name for f in
                        modpdf.cache_dir(area).glob("*.txt")}
        rules_path = self.docs(self.proj_a) / "rules.md"
        rules_path.write_text(
            rules_path.read_text(encoding="utf-8")
            + "\nThe walrusrule marker.\n", encoding="utf-8")
        problems = modpdf.refresh_project_modules(self.proj_a)
        self.assertEqual(problems, [])
        entries, _p = modpdf.load_manifest(area)
        rules = next(e for e in entries
                     if e["id"] == "project-rules")
        self.assertNotEqual(rules["source_hash"], hash_before)
        second = modpdf.extract_module(area, rules)
        self.assertIn("walrusrule", second["text"])
        cache_after = {f.name for f in
                       modpdf.cache_dir(area).glob("*.txt")}
        self.assertTrue(cache_after - cache_before)

    def test_removed_source_loses_its_module(self):
        self.scaffold_a()
        (self.docs(self.proj_a) / "soul.md").unlink()
        problems = modpdf.refresh_project_modules(self.proj_a)
        self.assertEqual(problems, [])
        entries, _p = modpdf.load_manifest(
            modpdf.project_area(self.proj_a))
        self.assertNotIn("project-soul",
                         {e["id"] for e in entries})


class MemoryTests(ProjectCase):

    def test_record_project_memory_refreshes_the_view(self):
        self.scaffold_a()
        problems = modpdf.record_project_memory(
            self.proj_a, "Decision",
            "The stock file stays JSON. The octopusdecision "
            "marker.")
        self.assertEqual(problems, [])
        memory = (self.docs(self.proj_a) / "memory.md").read_text(
            encoding="utf-8")
        self.assertIn("octopusdecision", memory)
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "unrelated words here"}],
            8192, project_root=self.proj_a)
        # Memory is standing: it loads without a keyword hit,
        # carrying the decision the next chat needs.
        self.assertIn("Project Memory", pack["loaded"])
        self.assertIn("octopusdecision", pack["text"])
        # And it stays inside its own project.
        other = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "unrelated words here"}],
            8192, project_root=self.proj_b)
        self.assertNotIn("octopusdecision", other["text"])


class AbsentScaffoldTests(ProjectCase):

    def test_project_without_scaffold_behaves_as_before(self):
        plain = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "hello there"}], 8192)
        with_project = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "hello there"}], 8192,
            project_root=self.proj_a)
        self.assertEqual(with_project["loaded"], plain["loaded"])
        self.assertEqual(with_project["text"], plain["text"])
        entries, _p = modpdf.load_manifest(
            modpdf.project_area(self.proj_a))
        self.assertEqual(entries, [])


class CreationSeedTests(ProjectCase):

    def test_creation_seeds_memory_from_the_project_record(self):
        root = Path(self.temp.name) / "newproj"
        root.mkdir(parents=True)
        proj.ensure_project(root, project_type="app")
        self.assertTrue(modpdf.seed_creation_memory(root))
        memory = (self.docs(root) / "memory.md").read_text(
            encoding="utf-8")
        self.assertIn("Type: app", memory)
        self.assertIn("Project created in Code Forge", memory)
        entries, _p = modpdf.load_manifest(
            modpdf.project_area(root))
        self.assertIn("project-memory",
                      {e["id"] for e in entries})
        # Seed-only: a second call changes nothing.
        self.assertFalse(modpdf.seed_creation_memory(root))


class ProjectInstructionsTests(ProjectCase):

    def test_instructions_become_a_project_module(self):
        area = modpdf.project_area(self.proj_a)
        (area / "instructions.md").write_text(
            "# Project instructions\n\nWrite commit messages in "
            "plain words. The heronstyle marker.\n",
            encoding="utf-8")
        problems = modpdf.refresh_project_modules(self.proj_a)
        self.assertEqual(problems, [])
        entries, _p = modpdf.load_manifest(area)
        by_id = {e["id"]: e for e in entries}
        self.assertIn("project-instructions", by_id)
        self.assertEqual(by_id["project-instructions"]["source"],
                         "project")
        pack = modpdf.assemble_pack(
            self.app_dir, "code",
            [{"role": "user", "content": "unrelated words"}],
            8192, project_root=self.proj_a)
        self.assertIn("Project Instructions", pack["loaded"])
        self.assertIn("heronstyle", pack["text"])

    def test_template_only_instructions_make_no_module(self):
        # ensure_project seeds instructions.md as comments only:
        # no body, no module.
        problems = modpdf.refresh_project_modules(self.proj_a)
        self.assertEqual(problems, [])
        entries, _p = modpdf.load_manifest(
            modpdf.project_area(self.proj_a))
        self.assertNotIn("project-instructions",
                         {e["id"] for e in entries})


class ModulesTabProjectGroupTests(ProjectCase):

    def test_project_group_lists_and_toggles_project_manifest(self):
        from PySide6.QtWidgets import QCheckBox
        from forge import main as main_mod
        self.scaffold_a()
        dialog = main_mod.CustomizeDialog(
            None, [], [], set(), set(), {},
            modules_app_dir=self.app_dir,
            modules_bundled_dir=BUNDLED_DIR,
            modules_sources=None,
            modules_project_root=str(self.proj_a))
        try:
            self.assertFalse(dialog._project_group.isHidden())
            boxes = dialog.findChildren(QCheckBox)
            texts = [b.text() for b in boxes]
            self.assertIn("Project Soul", texts)
            self.assertIn("Project Memory", texts)
            target = next(b for b in boxes
                          if b.text() == "Project Soul")
            self.assertTrue(target.isChecked())
            target.setChecked(False)
            entries, _p = modpdf.load_manifest(
                modpdf.project_area(self.proj_a))
            by_id = {e["id"]: e for e in entries}
            self.assertFalse(by_id["project-soul"]["enabled"])
            # The global manifest never heard of the project.
            global_entries, _p = modpdf.load_manifest(self.app_dir)
            self.assertNotIn("project-soul",
                             {e["id"] for e in global_entries})
        finally:
            dialog.close()

    def test_no_project_no_group(self):
        from forge import main as main_mod
        dialog = main_mod.CustomizeDialog(
            None, [], [], set(), set(), {},
            modules_app_dir=self.app_dir,
            modules_bundled_dir=BUNDLED_DIR,
            modules_sources=None)
        try:
            self.assertTrue(dialog._project_group.isHidden())
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()
