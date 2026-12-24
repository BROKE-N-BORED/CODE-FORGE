"""Modular PDF knowledge (modpdf) — owner-ordered build, 2026-11-21.

Knowledge the model needs (protocols, instructions, reference
material) lives in standalone PDF files on disk ("modules") instead
of riding in every prompt. At turn assembly, only the modules
relevant to the current turn are extracted and injected, inside a
strict token budget (MODPDF_BUDGET_FRACTION of the window). The
rest stay on disk and cost zero context.

Design rules this module keeps:

  * Module state lives in FILES (the manifest + the PDFs), never
    only in the transcript. Selection re-runs from disk on every
    turn, so the history fold cannot destroy it.
  * Extraction reuses the app's existing PDF text path
    (forge.tools.extract_document_text, then the ToUnicode reader
    in forge/converting.py for glyph-encoded PDFs). No second
    parser, no new dependency, no network.
  * Selection is deterministic: `always` modules first, then
    standing self modules in their modes, then relevance scoring
    (mode match strong, keyword hits in the latest user message
    weak and capped). Whole modules only, in score order, until
    the budget slice is full; a module that does not fit is
    skipped WITH a reason.
  * Self modules (source "self") are generated views of the
    app's own living stores (knowledge, learnings, guidelines,
    macros). The stores stay canonical; refresh_self_modules
    re-renders a view when its source text changes, and the
    extraction cache keys on the PDF bytes, so a stale view
    cannot survive a store write.
  * Nothing here raises into a turn: a corrupt manifest, a
    missing file, an unreadable PDF are problems on the pack,
    named in plain words (U32), never a broken turn.

Branch 2 (2026-11-21): a project carries its own modules in its
own folder. The editable sources are plain markdown in the
project's .forge/docs/ (soul.md, memory.md, rules.md,
design-philosophy.md, alongside the project's instructions.md and
its sources/ library); the generated PDFs and the project manifest
live in .forge/modules/, in this module's manifest format, entries
carrying source "project". One loader serves both stores inside
ONE shared budget slice, and project modules win ties (the most
specific knowledge first). Isolation is structural: a project's
store is only ever consulted when that project is the open one,
so its modules cannot load in another project or in a
project-less chat. The scaffold that seeds the docs is generated
from the project's real design plan and task list (see
generate_project_scaffold); Project Memory is self-updating
(record_project_memory refreshes its PDF in the same operation).

Qt-free: the only Qt touchpoint is the app's own markdown-to-PDF
conversion (forge/converting.py), called lazily at render time,
inside the app process where Qt already lives.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import date
from pathlib import Path

from . import context as context_mod

# --- named constants -------------------------------------------------

#: The share of the context window the whole module pack may use.
MODPDF_BUDGET_FRACTION = 0.20

#: Extraction cache entries are keyed by the PDF bytes' sha256 plus
#: this version; bump it when the extraction chain changes.
EXTRACTOR_VERSION = 1

#: Extracted text kept per module; longer text is cut and the cut
#: is recorded on the module record ("truncated").
MAX_EXTRACT_CHARS = 200_000

STORE_DIRNAME = "modules"
MANIFEST_NAME = "manifest.json"
CACHE_DIRNAME = "cache"
SELF_SRC_DIRNAME = "self-src"
BUNDLED_SEED_NAME = "modules.json"

SOURCE_BUNDLED = "bundled"
SOURCE_USER = "user"
SOURCE_SELF = "self"
SOURCE_PROJECT = "project"

# Branch 2: the project store lives in the project's own .forge
# area (forge/projects.py FORGE_DIR), sources in its docs folder.
PROJECT_FORGE_DIRNAME = ".forge"
PROJECT_DOCS_DIRNAME = "docs"
PROJECT_RENDER_SRC_DIRNAME = "render-src"

# Selection scoring: mode match is the strong signal, keyword hits
# in the latest user message are weak and capped.
MODE_MATCH_SCORE = 5
KEYWORD_HIT_SCORE = 2
KEYWORD_HITS_CAP = 3


# --- store layout ------------------------------------------------------

def store_dir(app_dir) -> Path:
    return Path(app_dir) / STORE_DIRNAME


def manifest_path(app_dir) -> Path:
    return store_dir(app_dir) / MANIFEST_NAME


def cache_dir(app_dir) -> Path:
    return store_dir(app_dir) / CACHE_DIRNAME


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return slug[:48] or "module"


# --- manifest ----------------------------------------------------------

_ENTRY_DEFAULTS = {
    "modes": "all",
    "keywords": [],
    "always": False,
    "enabled": True,
    "kind": "knowledge",
    "source": SOURCE_USER,
    "standing": False,
}


def _normalize_entry(raw):
    """One manifest entry with defaults filled, or None when the
    raw value cannot be a module (not a dict, no id, no file).
    Never raises: a bad entry is a skipped entry, not a crash."""
    if not isinstance(raw, dict):
        return None
    entry_id = str(raw.get("id") or "").strip()
    file_name = str(raw.get("file") or "").strip()
    if not entry_id or not file_name:
        return None
    entry = dict(_ENTRY_DEFAULTS)
    entry.update({k: v for k, v in raw.items() if v is not None})
    entry["id"] = entry_id
    entry["file"] = file_name
    entry["title"] = str(raw.get("title") or entry_id)
    entry["about"] = str(raw.get("about") or "")
    if entry["modes"] != "all":
        if isinstance(entry["modes"], (list, tuple)):
            entry["modes"] = [str(m).strip().lower()
                              for m in entry["modes"] if str(m).strip()]
        else:
            entry["modes"] = [str(entry["modes"]).strip().lower()] \
                if str(entry["modes"]).strip() else "all"
    if not isinstance(entry["keywords"], list):
        entry["keywords"] = [str(entry["keywords"])]
    entry["keywords"] = [str(k) for k in entry["keywords"]]
    entry["always"] = bool(entry["always"])
    entry["enabled"] = bool(entry["enabled"])
    entry["standing"] = bool(entry["standing"])
    return entry


def load_manifest(app_dir):
    """(entries, problems): the manifest's module entries, in
    manifest order, plus plain-words problems for anything that
    could not be read. A missing manifest is an empty store, not
    a problem. A corrupt manifest yields no entries and one
    problem naming the file. Never raises."""
    path = manifest_path(app_dir)
    if not path.is_file():
        return [], []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [], [f"The modules list at {path} could not be read "
                    f"({exc}); no modules were loaded."]
    if isinstance(data, dict):
        raw_entries = data.get("modules")
    else:
        raw_entries = data
    if not isinstance(raw_entries, list):
        return [], [f"The modules list at {path} has an unexpected "
                    "shape; no modules were loaded."]
    entries, problems = [], []
    seen = set()
    for raw in raw_entries:
        entry = _normalize_entry(raw)
        if entry is None:
            problems.append(
                "One entry in the modules list was skipped: it has "
                "no usable id or file name.")
            continue
        if entry["id"] in seen:
            problems.append(
                f"One entry in the modules list was skipped: the id "
                f"'{entry['id']}' appears twice.")
            continue
        seen.add(entry["id"])
        entries.append(entry)
    return entries, problems


def save_manifest(app_dir, entries) -> None:
    """Write the manifest atomically (temp file, then replace), so
    a crash mid-write never leaves a torn list behind."""
    folder = store_dir(app_dir)
    folder.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"modules": list(entries)}, ensure_ascii=False,
                         indent=1, sort_keys=True)
    tmp = folder / (MANIFEST_NAME + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, manifest_path(app_dir))


def ensure_store(app_dir, bundled_dir=None):
    """Create the store if needed and register the bundled starter
    modules (copying their PDFs in) when their entries are absent.
    Existing entries are never rewritten here: an owner's toggle
    on a bundled module survives. A bundled file that went missing
    from the store is copied back. Returns (entries, problems).
    Cheap no-op once the store exists."""
    folder = store_dir(app_dir)
    folder.mkdir(parents=True, exist_ok=True)
    cache_dir(app_dir).mkdir(parents=True, exist_ok=True)
    entries, problems = load_manifest(app_dir)
    if problems and not entries and manifest_path(app_dir).is_file():
        # A corrupt manifest: keep the evidence under a new name
        # and start the list fresh rather than failing every turn.
        quarantine = folder / "manifest.corrupt.json"
        try:
            if not quarantine.exists():
                os.replace(manifest_path(app_dir), quarantine)
        except OSError:
            pass
    changed = False
    if bundled_dir:
        seed_path = Path(bundled_dir) / BUNDLED_SEED_NAME
        seeds = []
        if seed_path.is_file():
            try:
                seed_data = json.loads(
                    seed_path.read_text(encoding="utf-8"))
                if isinstance(seed_data, dict):
                    seeds = seed_data.get("modules") or []
                elif isinstance(seed_data, list):
                    seeds = seed_data
            except Exception as exc:
                problems.append(
                    f"The bundled modules list could not be read "
                    f"({exc}); starter modules were not registered.")
        by_id = {e["id"]: e for e in entries}
        for raw in seeds:
            seed = _normalize_entry(raw)
            if seed is None:
                continue
            seed["source"] = SOURCE_BUNDLED
            bundled_pdf = Path(bundled_dir) / seed["file"]
            existing = by_id.get(seed["id"])
            if existing is None:
                if bundled_pdf.is_file():
                    try:
                        shutil.copyfile(
                            bundled_pdf, folder / seed["file"])
                    except OSError as exc:
                        problems.append(
                            f"The starter module '{seed['title']}' "
                            f"could not be copied into the store "
                            f"({exc}).")
                        continue
                entries.append(seed)
                by_id[seed["id"]] = seed
                changed = True
            else:
                target = folder / existing["file"]
                if not target.is_file() and bundled_pdf.is_file():
                    try:
                        shutil.copyfile(bundled_pdf, target)
                    except OSError:
                        pass
    if changed:
        try:
            save_manifest(app_dir, entries)
        except OSError as exc:
            problems.append(
                f"The modules list could not be saved ({exc}).")
    return entries, problems


# --- extraction (cached) ----------------------------------------------

def _pdf_text(data: bytes) -> str:
    """The app's existing PDF text path, in the app's own order:
    the stdlib literal-string extraction first, then the
    ToUnicode reader for glyph-encoded PDFs (the kind the app's
    own PDF writer produces). No new parser. The result goes
    through _clean_extracted: the app's writer draws the whole
    document into every page's stream (the page clip does the
    paginating), so the raw extraction repeats the text once per
    page, and Qt's text shaping folds some letter pairs into
    ligature glyphs."""
    text = None
    try:
        from .tools import extract_document_text
        text = extract_document_text(Path("module.pdf"), data)
    except Exception:
        text = None
    if text is None or not str(text).strip():
        try:
            from . import converting
            text = converting._pdf_text_tounicode(data)
        except Exception:
            text = ""
    return _clean_extracted(str(text or ""))


_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl",
              "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"}


def _clean_extracted(text: str) -> str:
    """Post-steps on extracted text (never a second parser):
    unfold ligature glyphs back to plain letters, and collapse
    the whole-text repetition the app's own PDF writer produces
    (one full copy of the document per page, in order). The
    collapse only fires when the ENTIRE line sequence is exact
    repetitions of one prefix (modulo trailing spaces), so real
    documents with repeated sections are untouched."""
    if not text:
        return ""
    for ligature, plain in _LIGATURES.items():
        text = text.replace(ligature, plain)
    lines = text.split("\n")
    total = len(lines)
    if total >= 2:
        first = lines[0].rstrip()
        period = None
        for p in range(1, total // 2 + 1):
            if total % p or lines[p].rstrip() != first:
                continue
            head = [line.rstrip() for line in lines[:p]]
            if all([line.rstrip() for line in lines[i:i + p]] == head
                   for i in range(p, total, p)):
                period = p
                break
        if period is not None:
            lines = lines[:period]
    return "\n".join(lines).strip()


def extract_module(app_dir, entry):
    """The module's text, from the extraction cache when the PDF
    bytes are unchanged. Returns a dict {text, truncated, tokens,
    problem}: problem is "" on success; a missing or unreadable
    file yields empty text and a plain-words problem. The cache
    key is the sha256 of the PDF bytes plus EXTRACTOR_VERSION, so
    a changed PDF always re-extracts."""
    path = store_dir(app_dir) / str(entry.get("file") or "")
    result = {"text": "", "truncated": False, "tokens": 0,
              "problem": ""}
    if not path.is_file():
        result["problem"] = (
            f"The module '{entry.get('title')}' names a PDF that "
            f"is not in the modules folder ({path.name}).")
        return result
    try:
        data = path.read_bytes()
    except OSError as exc:
        result["problem"] = (
            f"The module '{entry.get('title')}' could not be read "
            f"({exc}).")
        return result
    key = hashlib.sha256(data).hexdigest()
    folder = cache_dir(app_dir)
    text_file = folder / f"{key}-v{EXTRACTOR_VERSION}.txt"
    meta_file = folder / f"{key}-v{EXTRACTOR_VERSION}.json"
    if text_file.is_file() and meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            result["text"] = text_file.read_text(encoding="utf-8")
            result["truncated"] = bool(meta.get("truncated"))
            result["tokens"] = int(meta.get("tokens") or 0)
            return result
        except Exception:
            pass  # a torn cache entry re-extracts below
    text = _pdf_text(data)
    original_chars = len(text)
    truncated = original_chars > MAX_EXTRACT_CHARS
    if truncated:
        text = text[:MAX_EXTRACT_CHARS]
    tokens = context_mod.estimate_text(text)
    result.update({"text": text, "truncated": truncated,
                   "tokens": tokens})
    try:
        folder.mkdir(parents=True, exist_ok=True)
        text_file.write_text(text, encoding="utf-8")
        meta_file.write_text(json.dumps(
            {"original_chars": original_chars,
             "truncated": truncated, "tokens": tokens}),
            encoding="utf-8")
    except OSError:
        pass  # the cache is an optimization; a failed write is fine
    return result


def module_tokens(app_dir, entry) -> int:
    """The module's size in estimated tokens (its extracted text),
    or 0 when it cannot be read."""
    return extract_module(app_dir, entry)["tokens"]


# --- user modules --------------------------------------------------------

def add_user_module(app_dir, pdf_path, title, about, keywords, modes):
    """Copy a user-picked PDF into the store (never referenced in
    place) and register it. Returns the new entry. Raises OSError
    or ValueError with a plain-words message on failure: the
    caller shows it, nothing is registered."""
    src = Path(pdf_path)
    if not src.is_file():
        raise ValueError("That file does not exist.")
    if src.suffix.lower() != ".pdf":
        raise ValueError("Modules are PDF files. Pick a file whose "
                         "name ends in .pdf.")
    ensure_store(app_dir)
    entries, _problems = load_manifest(app_dir)
    base = _slug(title) or "module"
    entry_id = f"user-{base}"
    taken = {e["id"] for e in entries}
    n = 2
    while entry_id in taken:
        entry_id = f"user-{base}-{n}"
        n += 1
    file_name = f"{entry_id}.pdf"
    target = store_dir(app_dir) / file_name
    try:
        shutil.copyfile(src, target)
    except OSError as exc:
        raise ValueError(
            f"The file could not be copied into the modules "
            f"folder ({exc}).") from exc
    entry = _normalize_entry({
        "id": entry_id, "file": file_name,
        "title": str(title or base), "about": str(about or ""),
        "modes": modes, "keywords": list(keywords or []),
        "always": False, "enabled": True, "kind": "knowledge",
        "source": SOURCE_USER})
    entries.append(entry)
    save_manifest(app_dir, entries)
    return entry


def remove_module(app_dir, entry_id) -> bool:
    """Remove a module's entry and its PDF (when the file lives in
    the store). True when an entry was removed."""
    entries, _problems = load_manifest(app_dir)
    kept, removed = [], None
    for entry in entries:
        if entry["id"] == entry_id:
            removed = entry
        else:
            kept.append(entry)
    if removed is None:
        return False
    save_manifest(app_dir, kept)
    target = store_dir(app_dir) / removed["file"]
    try:
        if target.is_file() and target.parent == store_dir(app_dir):
            target.unlink()
    except OSError:
        pass
    return True


def set_enabled(app_dir, entry_id, enabled) -> bool:
    """Flip a module's enabled flag in the manifest (the Customize
    checkbox state IS manifest data). True when an entry changed."""
    entries, _problems = load_manifest(app_dir)
    changed = False
    for entry in entries:
        if entry["id"] == entry_id:
            entry["enabled"] = bool(enabled)
            changed = True
    if changed:
        save_manifest(app_dir, entries)
    return changed


def module_enabled(app_dir, entry_id):
    """One entry's enabled flag: True or False, or None when the
    store has no such entry (or its list cannot be read)."""
    entries, problems = load_manifest(app_dir)
    if problems:
        return None
    for entry in entries:
        if entry["id"] == entry_id:
            return bool(entry.get("enabled", True))
    return None


# --- self modules (generated views of the living stores) ---------------

_LIST_MARKER_RE = re.compile(r"^([ ]{0,3})([-*+])( )", re.M)
_NUMBERED_MARKER_RE = re.compile(r"^([ ]{0,3})(\d{1,9})([.)])( )", re.M)


def _render_source(markdown_text: str) -> str:
    """The markdown as the renderer must see it. Two escapes keep
    the store's words literal in the PDF:

    - Angle brackets are escaped (&lt; / &gt;): Qt's markdown
      parser reads a raw <word> as an HTML tag and swallows
      everything after it, so a store text that mentions <n> or
      <the file> would lose its tail. Escaped, the brackets
      render as the characters they are and extract back as
      themselves.
    - List markers at a line start are backslash-escaped: a
      markdown list item's bullet is drawn, not text, so the
      extraction would lose the "- " the owner's text carries.
      Escaped, the marker renders as plain text and the line
      extracts byte-for-byte."""
    text = str(markdown_text).replace("<", "&lt;").replace(
        ">", "&gt;")
    text = _LIST_MARKER_RE.sub(r"\1\\\2\3", text)
    text = _NUMBERED_MARKER_RE.sub(r"\1\2\\\3\4", text)
    return text


def render_markdown_pdf(app_dir, entry_id, markdown_text,
                        src_dirname=SELF_SRC_DIRNAME):
    """Render markdown to the module's PDF with the app's own
    markdown-to-PDF path. The render source is kept beside the
    store (self-src/ for the app store, render-src/ for a project
    store, whose canonical sources live in its docs folder) so
    the owner can see exactly what the view was rendered from.
    Writes to a temp PDF and replaces, so a failed render never
    tears the live file. Raises on failure; the caller reports
    it as a problem and keeps the old view."""
    folder = store_dir(app_dir)
    src_dir = folder / src_dirname
    src_dir.mkdir(parents=True, exist_ok=True)
    src = src_dir / f"{entry_id}.md"
    src.write_text(_render_source(markdown_text), encoding="utf-8")
    from . import converting
    tmp_pdf = folder / f"{entry_id}.pdf.tmp"
    converting._md_to_pdf(src, tmp_pdf)
    os.replace(tmp_pdf, folder / f"{entry_id}.pdf")


def refresh_self_modules(app_dir, sources):
    """Bring the self modules in line with the stores' current
    text. `sources` is the COMPLETE current set:
    {store_key: {title, about, modes, keywords, standing,
    markdown, workspace}}. A store whose markdown is blank loses
    its module; a store absent from the dict loses it too. A
    changed source re-renders its PDF (the extraction cache key
    changes with the bytes, so the new text is what loads). A
    failed render keeps the previous view and reports a problem.
    Returns a list of plain-words problems (possibly empty)."""
    problems = []
    ensure_store(app_dir)
    entries, load_problems = load_manifest(app_dir)
    problems.extend(load_problems)
    wanted = {}
    for store_key, spec in (sources or {}).items():
        if not isinstance(spec, dict):
            continue
        markdown = str(spec.get("markdown") or "")
        if not markdown.strip():
            continue
        wanted[f"self-{store_key}"] = (store_key, spec, markdown)
    by_id = {e["id"]: e for e in entries}
    changed = False
    # Drop self entries the current set no longer carries.
    for entry in list(entries):
        if entry.get("source") == SOURCE_SELF \
                and entry["id"] not in wanted:
            entries.remove(entry)
            by_id.pop(entry["id"], None)
            changed = True
            try:
                target = store_dir(app_dir) / entry["file"]
                if target.is_file():
                    target.unlink()
            except OSError:
                pass
    for entry_id, (store_key, spec, markdown) in wanted.items():
        digest = hashlib.sha256(
            markdown.encode("utf-8")).hexdigest()
        entry = by_id.get(entry_id)
        pdf_ok = entry is not None and (
            store_dir(app_dir) / entry["file"]).is_file()
        if entry is not None and entry.get("source_hash") == digest \
                and pdf_ok:
            # Same text: only metadata could have drifted.
            for key in ("title", "about", "modes", "keywords",
                        "standing"):
                if key in spec and entry.get(key) != spec[key]:
                    entry[key] = spec[key]
                    changed = True
            continue
        try:
            render_markdown_pdf(app_dir, entry_id, markdown)
        except Exception as exc:
            problems.append(
                f"The module view for '{spec.get('title')}' could "
                f"not be refreshed ({exc}); the previous view is "
                "still in place.")
            continue
        fresh = _normalize_entry({
            "id": entry_id, "file": f"{entry_id}.pdf",
            "title": spec.get("title") or entry_id,
            "about": spec.get("about") or "",
            "modes": spec.get("modes", "all"),
            "keywords": spec.get("keywords") or [],
            "always": False,
            "enabled": entry["enabled"] if entry else True,
            "kind": "knowledge", "source": SOURCE_SELF,
            "standing": bool(spec.get("standing"))})
        fresh["source_hash"] = digest
        if spec.get("workspace"):
            fresh["workspace"] = str(spec["workspace"])
        if entry is None:
            entries.append(fresh)
        else:
            entries[entries.index(entry)] = fresh
        by_id[entry_id] = fresh
        changed = True
    if changed:
        try:
            save_manifest(app_dir, entries)
        except OSError as exc:
            problems.append(
                f"The modules list could not be saved ({exc}).")
    return problems


# --- selection + budgeted pack assembly --------------------------------

def _mode_matches(entry, mode) -> bool:
    modes = entry.get("modes")
    if modes == "all":
        return True
    return str(mode or "").strip().lower() in (modes or [])


def _keyword_hits(entry, user_text_lower) -> int:
    hits = 0
    for keyword in entry.get("keywords") or []:
        word = str(keyword).strip().lower()
        if word and word in user_text_lower:
            hits += 1
    return hits


def latest_user_text(messages) -> str:
    """The newest user message's text in a history ("" when there
    is none). The ONLY transcript input selection uses: it is
    re-derived from whatever history the turn carries, folded or
    not, and all module state itself lives on disk. A fold
    summary riding as a user message is not the owner's words,
    so it is skipped and the search continues to the real
    message behind it."""
    try:
        from . import context as context_mod
        summary_prefix = context_mod.SUMMARY_PREFIX
    except Exception:
        summary_prefix = ""
    for message in reversed(list(messages or [])):
        if (message or {}).get("role") == "user":
            content = message.get("content")
            if not isinstance(content, str):
                return ""
            if summary_prefix and content.startswith(summary_prefix):
                continue
            return content
    return ""


def _store_candidates(store_root, entries, mode, user_lower, pack,
                      store_rank):
    """One store's loadable candidates for this turn. Appends
    the store's skips (with their plain-words reasons) and
    problems to the pack as it goes. A candidate is
    (group, -score, store_rank, index, entry, segment, cost):
    group and score are branch 1's ordering (always first, then
    standing, then relevance), and store_rank breaks ties
    between stores — the project store ranks 0, the global store
    1, so on an exact tie the project's module loads first (the
    most specific knowledge in the room)."""
    candidates = []
    for index, entry in enumerate(entries):
        title = entry["title"]
        if not entry.get("enabled", True):
            pack["skipped"].append((title, "turned off in Customize"))
            continue
        got = extract_module(store_root, entry)
        if got["problem"]:
            pack["problems"].append(got["problem"])
            pack["skipped"].append(
                (title, "its PDF could not be read"))
            continue
        text = got["text"].strip()
        if not text:
            pack["skipped"].append(
                (title, "no readable text could be extracted "
                        "from its PDF"))
            continue
        entry["truncated"] = got["truncated"]
        mode_match = _mode_matches(entry, mode)
        hits = _keyword_hits(entry, user_lower) if user_lower else 0
        if entry.get("always"):
            group, score = 0, 0
        elif entry.get("standing") and mode_match:
            group, score = 1, MODE_MATCH_SCORE
        elif user_lower and ((mode_match and hits >= 1)
                             or hits >= KEYWORD_HITS_CAP):
            score = (MODE_MATCH_SCORE if mode_match else 0) \
                + KEYWORD_HIT_SCORE * min(hits, KEYWORD_HITS_CAP)
            group = 2
        else:
            pack["skipped"].append(
                (title, "not relevant to this turn"))
            continue
        segment = f"## {title}\n{text}"
        candidates.append((group, -score, store_rank, index, entry,
                           segment,
                           context_mod.estimate_text(segment)))
    return candidates


def assemble_pack(app_dir, mode, messages, num_ctx, self_sources=None,
                  bundled_dir=None, project_root=None):
    """Select and load this turn's modules. Returns a pack dict:
    {text, tokens, loaded, skipped, problems} — text is the one
    delimited block to inject ("" when nothing loaded), loaded
    the titles that rode, skipped a list of (title, reason) for
    every module that did not, problems plain-words notes about
    anything unreadable (U32). Never raises.

    One loader, two stores (branch 2): when project_root names
    the open project, that project's own store joins the global
    store inside the SAME budget slice, and project modules win
    ties. With no project_root, no project store is consulted at
    all — a project's modules can only ever load while that
    project is open."""
    pack = {"text": "", "tokens": 0, "loaded": [], "skipped": [],
            "problems": []}
    try:
        _entries, ensure_problems = ensure_store(app_dir, bundled_dir)
        pack["problems"].extend(ensure_problems)
        if self_sources is not None:
            pack["problems"].extend(
                refresh_self_modules(app_dir, self_sources))
        entries, problems = load_manifest(app_dir)
        pack["problems"].extend(problems)
    except Exception as exc:  # a broken store never breaks a turn
        pack["problems"].append(
            f"Knowledge modules were unavailable this turn ({exc}).")
        return pack
    mode = str(mode or "").strip().lower()
    user_text = latest_user_text(messages)
    user_lower = user_text.lower()
    try:
        budget = int(num_ctx or 0)
    except Exception:
        budget = 0
    slice_tokens = int(budget * MODPDF_BUDGET_FRACTION)
    candidates = _store_candidates(app_dir, entries, mode, user_lower,
                                   pack, store_rank=1)
    if project_root:
        try:
            pack["problems"].extend(
                refresh_project_modules(project_root))
            p_area = project_area(project_root)
            p_entries, p_problems = load_manifest(p_area)
            pack["problems"].extend(p_problems)
            candidates += _store_candidates(
                p_area, p_entries, mode, user_lower, pack,
                store_rank=0)
        except Exception as exc:  # a broken project store neither
            # breaks the turn nor blocks the global modules
            pack["problems"].append(
                f"The open project's modules were unavailable this "
                f"turn ({exc}).")
    candidates.sort(key=lambda c: (c[0], c[1], c[2], c[3]))
    used = 0
    segments = []
    for _group, _neg, _rank, _index, entry, segment, cost in candidates:
        title = entry["title"]
        if used + cost <= slice_tokens:
            segments.append(segment)
            used += cost
            pack["loaded"].append(title)
        else:
            pack["skipped"].append(
                (title, f"needs about {cost} tokens but only "
                        f"{max(0, slice_tokens - used)} are left in "
                        "the module budget"))
    if segments:
        header = ("Knowledge modules loaded for this turn. These "
                  "came from PDF files on disk; only the modules "
                  "relevant to this turn are here.")
        block = "\n".join(
            [context_mod.MODULES_BLOCK_BEGIN, header] + segments
            + [context_mod.MODULES_BLOCK_END])
        pack["text"] = block
        pack["tokens"] = context_mod.estimate_text(block)
    return pack


# --- project modules (branch 2) ------------------------------------
#
# A project's store roots at its .forge area: every store function
# above takes a root and works under <root>/modules, so the global
# store (root = APP_DIR) and a project store (root = the project's
# .forge) share the manifest, extraction, cache and render code
# unchanged. Only the wanted-set builder and the scaffold are new.

#: The four named project docs: key -> manifest metadata. The
#: titles are Joshua's names for them (2026-11-21). Memory and
#: Rules are standing (they carry the project's state and its
#: binding constraints); Soul and Design Philosophy load by
#: relevance like any other module.
PROJECT_DOC_SPECS = {
    "soul": {
        "title": "Project Soul",
        "about": "What this project is and why it exists, from "
                 "its design plan.",
        "modes": "all",
        "keywords": ["soul", "purpose", "project", "about",
                     "overview", "identity", "goal", "mission"],
        "standing": False},
    "memory": {
        "title": "Project Memory",
        "about": "The project's own memory: its task list, "
                 "decisions and progress, kept up to date as "
                 "work lands.",
        "modes": "all",
        "keywords": ["memory", "status", "progress", "decided",
                     "decision", "decisions", "history", "state",
                     "tasks", "stand", "where"],
        "standing": True},
    "rules": {
        "title": "Project Rules",
        "about": "The rules this project works under, from its "
                 "design plan: what is out of scope, what is "
                 "assumed, what done means.",
        "modes": ["plan", "review", "code", "architect"],
        "keywords": ["rule", "rules", "constraint", "constraints",
                     "scope", "allowed", "never", "must"],
        "standing": True},
    "design-philosophy": {
        "title": "Project Design Philosophy",
        "about": "How this project should look and feel, from "
                 "its design document.",
        "modes": ["design", "architect", "code", "write"],
        "keywords": ["design", "philosophy", "look", "style",
                     "feel", "principles", "visual"],
        "standing": False},
}

_PROJECT_INSTRUCTIONS_SPEC = {
    "title": "Project Instructions",
    "about": "The owner's own instructions for this project "
             "(.forge/instructions.md).",
    "modes": "all",
    "keywords": ["instructions", "behave", "behavior", "style",
                 "conventions"],
    "standing": True}

_PROJECT_SOURCE_SUFFIXES = (".pdf", ".md", ".txt")


def project_area(project_root) -> Path:
    """The project's .forge area: the project store's root, the
    same role APP_DIR plays for the global store."""
    return Path(project_root) / PROJECT_FORGE_DIRNAME


def project_docs_dir(project_root) -> Path:
    return project_area(project_root) / PROJECT_DOCS_DIRNAME


def _project_wanted(project_root):
    """The project store's complete current wanted set:
    {entry_id: spec}, a spec carrying title/about/modes/
    keywords/standing plus either "markdown" (rendered to a PDF
    view) or "pdf_bytes" (a source PDF, copied in). Sources of
    truth, in order: the four docs in .forge/docs/, the project's
    instructions.md (when it carries real body text, not only
    its comment template), and the readable files in the
    project's sources library. Anything unreadable is simply
    absent; the sync below removes its stale view."""
    root = Path(project_root)
    area = project_area(root)
    wanted = {}
    docs = area / PROJECT_DOCS_DIRNAME
    for key, spec in PROJECT_DOC_SPECS.items():
        try:
            markdown = (docs / f"{key}.md").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not markdown.strip():
            continue
        entry = dict(spec)
        entry["markdown"] = markdown
        wanted[f"project-{key}"] = entry
    try:
        raw = (area / "instructions.md").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    body = "\n".join(line for line in raw.splitlines()
                     if not line.startswith("#")).strip()
    if body:
        entry = dict(_PROJECT_INSTRUCTIONS_SPEC)
        entry["markdown"] = raw
        wanted["project-instructions"] = entry
    base = area / "sources"
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if path.name.lower() == "prompt.md":
                # A folder's PROMPT.md is its rule sheet, not a
                # library source: it already rides live through
                # the folder-prompt path (forge/projects.py).
                continue
            suffix = path.suffix.lower()
            if suffix not in _PROJECT_SOURCE_SUFFIXES:
                continue
            rel = str(path.relative_to(base))
            entry_id = "project-src-" + _slug(
                rel.rsplit(".", 1)[0])
            if entry_id in wanted:
                continue  # a name collision: the first file wins
            words = [w for w in re.split(r"[^a-z0-9]+",
                                         rel.lower()) if len(w) >= 3]
            entry = {
                "title": f"Project source: {rel}",
                "about": "A source file in this project's "
                         "library (.forge/sources).",
                "modes": "all",
                "keywords": ["source", "sources", "reference"]
                + words,
                "standing": False}
            try:
                if suffix == ".pdf":
                    entry["pdf_bytes"] = path.read_bytes()
                else:
                    entry["markdown"] = path.read_text(
                        encoding="utf-8", errors="replace")
            except OSError:
                continue
            if entry.get("markdown") is not None \
                    and not entry["markdown"].strip():
                continue
            wanted[entry_id] = entry
    return wanted


def refresh_project_modules(project_root):
    """Bring the project's module views in line with its current
    sources (the refresh_self_modules pattern, project-scoped).
    A changed source re-renders or re-copies its PDF (the
    extraction cache key changes with the bytes, so the new text
    is what loads); a source that went away loses its module; a
    failed render keeps the previous view and reports a problem.
    The owner's enabled toggles survive. Returns plain-words
    problems (possibly empty). Never raises."""
    problems = []
    if not project_root:
        return problems
    root = Path(project_root)
    area = project_area(root)
    try:
        ensure_store(area)
        entries, load_problems = load_manifest(area)
    except Exception as exc:
        return [f"The project modules list could not be read "
                f"({exc})."]
    problems.extend(load_problems)
    wanted = _project_wanted(root)
    by_id = {e["id"]: e for e in entries}
    changed = False
    for entry in list(entries):
        if entry.get("source") == SOURCE_PROJECT \
                and entry["id"] not in wanted:
            entries.remove(entry)
            by_id.pop(entry["id"], None)
            changed = True
            try:
                target = store_dir(area) / entry["file"]
                if target.is_file():
                    target.unlink()
            except OSError:
                pass
    for entry_id, spec in wanted.items():
        if "pdf_bytes" in spec:
            digest = hashlib.sha256(spec["pdf_bytes"]).hexdigest()
        else:
            digest = hashlib.sha256(
                spec["markdown"].encode("utf-8")).hexdigest()
        entry = by_id.get(entry_id)
        pdf_ok = entry is not None and (
            store_dir(area) / entry["file"]).is_file()
        if entry is not None and entry.get("source_hash") == digest \
                and pdf_ok:
            for key in ("title", "about", "modes", "keywords",
                        "standing"):
                if entry.get(key) != spec[key]:
                    entry[key] = spec[key]
                    changed = True
            continue
        try:
            if "pdf_bytes" in spec:
                folder = store_dir(area)
                folder.mkdir(parents=True, exist_ok=True)
                tmp = folder / f"{entry_id}.pdf.tmp"
                tmp.write_bytes(spec["pdf_bytes"])
                os.replace(tmp, folder / f"{entry_id}.pdf")
            else:
                render_markdown_pdf(
                    area, entry_id, spec["markdown"],
                    src_dirname=PROJECT_RENDER_SRC_DIRNAME)
        except Exception as exc:
            problems.append(
                f"The module view for '{spec['title']}' could "
                f"not be refreshed ({exc}); the previous view is "
                "still in place.")
            continue
        fresh = _normalize_entry({
            "id": entry_id, "file": f"{entry_id}.pdf",
            "title": spec["title"], "about": spec["about"],
            "modes": spec["modes"], "keywords": spec["keywords"],
            "always": False,
            "enabled": entry["enabled"] if entry else True,
            "kind": "knowledge", "source": SOURCE_PROJECT,
            "standing": bool(spec["standing"])})
        fresh["source_hash"] = digest
        fresh["workspace"] = str(root)
        if entry is None:
            entries.append(fresh)
        else:
            entries[entries.index(entry)] = fresh
        by_id[entry_id] = fresh
        changed = True
    if changed:
        try:
            save_manifest(area, entries)
        except OSError as exc:
            problems.append(
                f"The project modules list could not be saved "
                f"({exc}).")
    return problems


def _collapse(text: str) -> str:
    """A document section as one compact line: the plan's own
    words, whitespace folded. The scaffold's compact style is
    structural: short headed lines and the plan's own lists, not
    rewritten shorthand."""
    return " ".join(str(text or "").split())


def generate_project_scaffold(project_root, plan_text="",
                              design_text="", architect_text="",
                              project_name=""):
    """Seed the project's doc sources from its real design plan
    and task list. Soul takes the plan's Goal; Rules its Out of
    scope, Assumptions and Success criteria; Design Philosophy
    the design document's Look & feel (or the architect
    document's Decisions); Memory the plan's Goal and its Steps
    as the task list. Seed-only: a doc that already exists is
    never overwritten, and a doc whose source sections are
    absent is not created at all (no boilerplate). Returns
    (created_keys, problems); rendering the PDFs is the
    refresh's job, run here when anything was created."""
    created, problems = [], []
    root = Path(project_root)
    docs = project_docs_dir(root)
    name = project_name or root.name
    from . import modes as modes_mod
    from . import planning as planning_mod
    plan = plan_text or ""
    goal = modes_mod.section_body(plan, "Goal") if plan else None

    def missing(key):
        return not (docs / f"{key}.md").exists()

    def write(key, text):
        try:
            docs.mkdir(parents=True, exist_ok=True)
            (docs / f"{key}.md").write_text(text, encoding="utf-8")
            created.append(key)
        except OSError as exc:
            problems.append(
                f"The project doc '{key}' could not be written "
                f"({exc}).")

    if goal and goal.strip() and missing("soul"):
        write("soul", f"# Project Soul: {name}\n\n"
                      f"Purpose: {_collapse(goal)}\n")
    if plan and missing("rules"):
        chunks = []
        for section in ("Out of scope", "Assumptions",
                        "Success criteria"):
            body = modes_mod.section_body(plan, section)
            if body and body.strip():
                chunks.append(f"## {section}\n{body.strip()}")
        if chunks:
            write("rules", f"# Project Rules: {name}\n\n"
                           + "\n\n".join(chunks) + "\n")
    if missing("design-philosophy"):
        body, heading = None, None
        if design_text:
            body = modes_mod.section_body(design_text, "Look & feel")
            heading = "Look and feel"
        if not (body and body.strip()) and architect_text:
            body = modes_mod.section_body(architect_text,
                                          "Decisions")
            heading = "Decisions"
        if body and body.strip():
            write("design-philosophy",
                  f"# Project Design Philosophy: {name}\n\n"
                  f"## {heading}\n{body.strip()}\n")
    if plan and missing("memory"):
        chunks = [f"# Project Memory: {name}",
                  f"Started: {date.today().isoformat()}"]
        if goal and goal.strip():
            chunks.append(f"Goal: {_collapse(goal)}")
        steps = planning_mod.extract_steps(plan) or []
        if steps:
            chunks.append(
                "## Task list from the plan\n"
                + "\n".join(f"- [ ] {step}" for step in steps))
        chunks.append("## Log")
        write("memory", "\n\n".join(chunks) + "\n")
    if created:
        problems.extend(refresh_project_modules(root))
    return created, problems


def seed_creation_memory(project_root):
    """Seed Project Memory when a project is created, from the
    project's own record (name, type, creation date in its
    settings). At creation there is no plan yet, so Soul, Rules
    and Design Philosophy wait for real plan and design content
    rather than being filled with template text. Seed-only.
    Returns True when the memory source was written."""
    root = Path(project_root)
    area = project_area(root)
    target = area / PROJECT_DOCS_DIRNAME / "memory.md"
    if target.exists():
        return False
    ptype, created = "generic", date.today().isoformat()
    try:
        data = json.loads((area / "settings.json").read_text(
            encoding="utf-8"))
        if isinstance(data, dict):
            ptype = str(data.get("project_type") or ptype)
            created = str(data.get("created") or created)
    except Exception:
        pass
    text = (f"# Project Memory: {root.name}\n\n"
            f"Created: {created}\nType: {ptype}\n\n"
            f"## Log\n\n"
            f"- {date.today().isoformat()}: Project created in "
            "Code Forge.\n")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    except OSError:
        return False
    refresh_project_modules(root)
    return True


def record_project_memory(project_root, title, body):
    """Record one decision or progress note in the project's
    memory: append a dated entry to .forge/docs/memory.md and
    refresh the Project Memory module view in the same
    operation, so the next turn (and the next chat) reads it.
    Returns plain-words problems (possibly empty)."""
    root = Path(project_root)
    target = project_docs_dir(root) / "memory.md"
    stamp = date.today().isoformat()
    entry_text = (f"## {stamp}: {str(title or 'Note').strip()}\n\n"
                  f"{str(body or '').strip()}\n")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            current = target.read_text(
                encoding="utf-8", errors="replace")
            text = current.rstrip() + "\n\n" + entry_text
        else:
            text = (f"# Project Memory: {root.name}\n\n## Log\n\n"
                    + entry_text)
        target.write_text(text, encoding="utf-8")
    except OSError as exc:
        return [f"The project memory could not be updated "
                f"({exc})."]
    return refresh_project_modules(root)
