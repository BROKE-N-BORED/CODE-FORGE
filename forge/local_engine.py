"""The built-in local engine: Forge-side residency over the
vendored Fyrn engine (the 2026-11-19 embed order).

Code Forge ships the Fyrn engine inside the app folder
(``engine/fyrn/``, copied byte-for-byte from the engine package
and never edited) and runs it in-process. This module is the
only Forge code that touches it. It owns:

- discovery: the models on this PC — GGUF files in Forge's own
  models folder first, then the models an Ollama install has
  already downloaded (the engine's own discovery reads that
  store read-only; the folder wins a name both carry);
- residency: ONE model loaded at a time, always through the
  engine's ModelController, so the RAM fit check is never
  bypassed. Asking for a different model unloads the current
  one and loads the new one; asking for the loaded model
  reuses it. A fit refusal is a plain-words state (the
  controller's own wording), never a traceback and never a
  force option;
- keep_alive as idle-unload policy: the value a generation
  carries becomes the loaded model's idle timer (the driver
  session policy, a seat's shorter one), and 0 unloads the
  model the moment its generation finishes.

The engine is imported lazily, inside the calls that need it:
importing this module never imports the engine, so the app
(and the test suite) starts cleanly on a machine where the
engine wheel is missing — the failure surfaces, in plain
words, at the first local generation, not at import time.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

# The vendored engine package lives at <app folder>/engine/fyrn;
# EMBED.md's wiring puts <app folder>/engine on sys.path.
ENGINE_DIR = Path(__file__).resolve().parent.parent / "engine"

# How often an idle-unload timer checks in is not a knob: the
# timer is a threading.Timer armed for the exact deadline.
_HEARTBEAT_JOIN_SECONDS = 1.0


class LocalEngineError(RuntimeError):
    """A plain-words local-engine failure. The contract client
    converts these to its own error type at the seam; nothing
    here ever raises a traceback-shaped message at the owner."""


class GenerationStopped(Exception):
    """The generation was stopped (the owner's cancel) before
    or inside the engine call. The client ends the stream
    cleanly on this, the way a stopped stream has always
    settled."""


def ensure_engine_path() -> None:
    """Put the app folder's engine/ directory on sys.path (the
    EMBED.md wiring), once. A missing directory is not an error
    here: the import inside the call that needs the engine is
    what reports it, in plain words, at use time."""
    path = str(ENGINE_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)


def default_models_dir() -> Path:
    """Forge's app-data models folder — the one folder the
    embedded engine loads downloads into and scans first. The
    path mirrors forge.main's APP_DIR (the per-user app data
    dir); it is restated here because the client layer cannot
    import the window layer."""
    return (Path.home() / ".local" / "share"
            / "linux-forge-agent-shell" / "models")


def warm_engine() -> bool:
    """The startup warm (EMBED.md): import the engine's heavy
    module once, early, on a background thread, so the first
    load does not pay the 70-90 s import inside the load.
    Failure-quiet by contract: a missing engine is not an
    error here — the first load reports it. Returns what the
    engine's own warm_engine returns."""
    try:
        ensure_engine_path()
        from fyrn.runner import warm_engine as _warm
        return bool(_warm())
    except Exception:
        return False


# ------------------------------------------------------------------
# keep_alive -> idle policy
# ------------------------------------------------------------------
KEEP_NOW = "now"          # unload the moment the generation ends
KEEP_IDLE = "idle"        # unload after N idle seconds
KEEP_FOREVER = "forever"  # no idle unload
KEEP_DEFAULT = "default"  # no instruction: leave the policy as it is

_ZERO_WORDS = ("0", "0s", "0m", "0h")


def parse_keep_alive(value):
    """A chat_stream keep_alive value as an idle policy:
    (KEEP_NOW, 0.0), (KEEP_IDLE, seconds), (KEEP_FOREVER, None)
    or (KEEP_DEFAULT, None). Mirrors the bridge's own reading
    (0 / "0" / "0s" / "0m" / "0h" unload at once) and adds the
    duration strings Forge itself passes ("30m", "5m"). A
    negative number is Ollama's keep-forever. Anything
    unrecognizable is KEEP_DEFAULT — a garbled policy must
    never unload a model out from under the owner."""
    if value is None or isinstance(value, bool):
        return (KEEP_DEFAULT, None)
    if isinstance(value, (int, float)):
        if value == 0:
            return (KEEP_NOW, 0.0)
        if value < 0:
            return (KEEP_FOREVER, None)
        return (KEEP_IDLE, float(value))
    text = str(value).strip().lower()
    if not text:
        return (KEEP_DEFAULT, None)
    if text in _ZERO_WORDS:
        return (KEEP_NOW, 0.0)
    if text in ("-1", "-1s", "-1m", "-1h"):
        return (KEEP_FOREVER, None)
    multiplier = 1.0
    digits = text
    for suffix, mult in (("s", 1.0), ("m", 60.0), ("h", 3600.0),
                         ("d", 86400.0)):
        if text.endswith(suffix):
            digits = text[:-1]
            multiplier = mult
            break
    try:
        seconds = float(digits) * multiplier
    except ValueError:
        return (KEEP_DEFAULT, None)
    if seconds <= 0:
        return (KEEP_NOW, 0.0)
    return (KEEP_IDLE, seconds)


# ------------------------------------------------------------------
# Name matching (the seats rule: same repo, tags that do not
# conflict — a missing tag matches any)
# ------------------------------------------------------------------
def _split_tag(tag):
    text = str(tag or "").strip().lower()
    if ":" in text:
        repo, _, tg = text.rpartition(":")
        if repo and "/" not in tg:
            return repo, tg
    return text, None


def names_match(candidate, wanted) -> bool:
    """True when `candidate` (a listed model name) can serve a
    request for `wanted`: exact match, or the tag-tolerant
    seats rule."""
    if str(candidate or "") == str(wanted or ""):
        return True
    c_repo, c_tag = _split_tag(candidate)
    w_repo, w_tag = _split_tag(wanted)
    if not c_repo or c_repo != w_repo:
        return False
    if c_tag is None or w_tag is None:
        return True
    return c_tag == w_tag


# ------------------------------------------------------------------
# Message conversion: Forge's history in the engine's shape
# (the same conversion the Fyrn bridge performs on /api/chat
# requests — system entries first, assistant tool calls in the
# engine's shape with arguments as a mapping, tool results
# carried through with their call id and name).
# ------------------------------------------------------------------
def engine_tool_calls(message) -> list:
    """An assistant message's stored tool_calls (the Ollama
    shape Forge keeps) in the shape the engine's chat
    templates apply: arguments as a mapping — a JSON-string
    arguments is parsed, an unreadable one becomes an empty
    mapping (the bridge's proven rule: the engine refuses a
    JSON string when it renders the conversation back)."""
    import json
    calls = []
    for entry in (message or {}).get("tool_calls") or []:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function") or {}
        if not isinstance(function, dict):
            continue
        name = function.get("name") or ""
        if not name:
            continue
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        calls.append({
            "id": entry.get("id") or "",
            "type": "function",
            "function": {"name": name, "arguments": arguments}})
    return calls


def engine_turn_messages(messages) -> list:
    """The whole conversation in engine shape: system entries
    first (in order), then every turn in order. Non-dict
    entries and empty system messages are dropped, content is
    text or "" — the bridge's _chat_request rules, restated
    for the in-process path so both transports feed the model
    the same conversation."""
    systems, turns = [], []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if not isinstance(content, str):
            content = ""
        if role == "system":
            if content.strip():
                systems.append({"role": "system", "content": content})
        elif role in ("user", "assistant"):
            turn = {"role": role, "content": content}
            if role == "assistant":
                calls = engine_tool_calls(message)
                if calls:
                    turn["tool_calls"] = calls
            turns.append(turn)
        elif role == "tool":
            turns.append({
                "role": "tool",
                "tool_call_id": message.get("tool_call_id") or "",
                "name": (message.get("name")
                         or message.get("tool_name") or ""),
                "content": content})
    return systems + turns


def validated_tools(tools):
    """The client's tool definitions as the engine takes them:
    a non-empty list of dicts, passed through untouched, or
    None when the request offers none. A malformed surface is
    a plain error, never a silent drop (the bridge's 400
    rule, in-process)."""
    if tools is None:
        return None
    if not isinstance(tools, list) \
            or any(not isinstance(t, dict) for t in tools):
        raise LocalEngineError(
            "The request's tools were not a list of tool "
            "definitions, so nothing was sent. Start a new "
            "conversation and try again.")
    return tools or None


# Vision architectures the engine loads a projector for (the
# runner's own list, restated for the not-loaded show answer).
_VISION_ARCHES = ("qwen3vl", "qwen2vl", "llava", "minicpmv")


class ModelManager:
    """Forge-side residency over the engine's ModelController.

    One manager per models folder per process (see
    shared_manager): every client in the app shares it, so
    "one model at a time" holds across windows and workers,
    not just within one client. All engine contact is lazy —
    constructing a manager imports nothing.
    """

    def __init__(self, models_dir, runner_factory=None,
                 free_ram_fn=None, store_dirs=None):
        self.models_dir = Path(models_dir)
        self._runner_factory = runner_factory
        self._free_ram_fn = free_ram_fn
        self._store_dirs = store_dirs
        self._lock = threading.RLock()
        self._gen_lock = threading.Lock()
        self._controller = None
        self._current_name = None
        self._current_n_ctx = None
        self._load_warning = ""
        self._idle_timer = None
        self._idle_deadline = None

    # -- engine access (lazy) ------------------------------------
    def _new_controller(self):
        ensure_engine_path()
        try:
            from fyrn.core import ModelController
            if self._runner_factory is not None:
                runner = self._runner_factory()
            else:
                from fyrn.runner import LlamaRunner
                runner = LlamaRunner(free_ram_fn=self._free_ram_fn)
        except ImportError as exc:
            raise LocalEngineError(
                "The built-in engine is not installed correctly "
                f"({exc}). Run the Code Forge installer again; "
                "it puts the engine in place and checks it by "
                "importing it.") from exc
        return ModelController(runner, free_ram_fn=self._free_ram_fn)

    def _controller_or_raise(self):
        if self._controller is None:
            self._controller = self._new_controller()
        return self._controller

    # -- discovery -------------------------------------------------
    def list_models(self) -> list:
        """Every model the embedded engine can see, as entry
        dicts {name, path, size, description, source, facts,
        digest}: Forge's models folder first (a folder entry
        wins a name the store also carries), then the Ollama
        store's models. Folder names are the file name without
        its .gguf ending, except a file the curated downloader
        placed, which carries its roster tag again."""
        ensure_engine_path()
        try:
            from fyrn.core import scan_models
            from fyrn.discover import discover_ollama_models
        except ImportError as exc:
            raise LocalEngineError(
                "The built-in engine is not installed correctly "
                f"({exc}). Run the Code Forge installer again; "
                "it puts the engine in place and checks it by "
                "importing it.") from exc
        folder_models, _skipped = scan_models(self.models_dir)
        store_models, _warnings = discover_ollama_models(
            self._store_dirs)
        entries = []
        seen = set()
        for raw in folder_models:
            entry = self._folder_entry(raw)
            entries.append(entry)
            seen.add(entry["name"].lower())
        for raw in store_models:
            if raw["name"].lower() in seen:
                continue
            entries.append(self._store_entry(raw))
        return entries

    def _folder_entry(self, raw) -> dict:
        path = Path(raw["path"])
        name = path.name
        if name.lower().endswith(".gguf"):
            name = name[:-len(".gguf")]
        # A file the curated downloader placed carries its
        # roster tag again (the downloader names the file by
        # slug; the tag is the name the seats know).
        try:
            from . import model_download as download_mod
            tag = download_mod.tag_for_filename(path.name)
        except Exception:
            tag = None
        if tag:
            name = tag
        return {"name": name, "path": path,
                "size": int(raw.get("size") or 0),
                "description": raw.get("description") or "",
                "source": "folder",
                "facts": raw.get("facts") or {},
                "digest": None}

    @staticmethod
    def _store_entry(raw) -> dict:
        path = Path(raw["path"])
        digest = None
        # An Ollama blob's file name IS its digest
        # (sha256-<hex>): the tags answer can carry it honestly.
        if path.name.startswith("sha256-"):
            digest = "sha256:" + path.name[len("sha256-"):]
        return {"name": raw["name"], "path": path,
                "size": int(raw.get("size") or 0),
                "description": raw.get("description") or "",
                "source": "ollama",
                "facts": raw.get("facts") or {},
                "digest": digest}

    def resolve(self, name) -> dict | None:
        """The discovery entry that serves a request for
        `name`, or None when no listed model matches."""
        wanted = str(name or "").strip()
        if not wanted:
            return None
        entries = self.list_models()
        for entry in entries:
            if entry["name"] == wanted:
                return entry
        for entry in entries:
            if names_match(entry["name"], wanted):
                return entry
        return None

    # -- residency ---------------------------------------------------
    @property
    def current_name(self):
        return self._current_name

    @property
    def load_warning(self) -> str:
        return self._load_warning

    def is_loaded(self) -> bool:
        return self._controller is not None \
            and self._controller.is_loaded

    def ensure_loaded(self, name, n_ctx=None) -> dict:
        """Load `name` (or reuse it) through the fit check and
        return its discovery entry. Raises LocalEngineError in
        plain words for every refusal: not on this PC, does
        not fit (the controller's own wording), file broken,
        engine missing."""
        with self._lock:
            entry = self.resolve(name)
            if entry is None:
                raise LocalEngineError(
                    f"'{name}' is not on this PC yet. Open the "
                    "Models window to download it, or pick a "
                    "model that is already here.")
            controller = self._controller_or_raise()
            if controller.is_loaded \
                    and self._current_name is not None \
                    and names_match(self._current_name,
                                    entry["name"]) \
                    and (n_ctx is None
                         or self._current_n_ctx is None
                         or int(n_ctx) == int(self._current_n_ctx)):
                return entry
            from fyrn.core import ModelNotFoundError, \
                ModelTooBigError
            from fyrn.runner import RunnerError
            try:
                result = controller.load(
                    entry["path"], display_name=entry["name"],
                    n_ctx=n_ctx)
            except (ModelTooBigError, ModelNotFoundError,
                    RunnerError) as exc:
                raise LocalEngineError(str(exc)) from exc
            self._current_name = entry["name"]
            # The reuse comparison keys on the size that was
            # ASKED for, not the runner's clamped result: a
            # model whose trained context is smaller than the
            # ask loads clamped, and comparing asks keeps that
            # load reusable instead of reloading every turn.
            # With no ask, the runner's own pick is the record.
            if n_ctx is not None:
                self._current_n_ctx = int(n_ctx)
            else:
                self._current_n_ctx = getattr(
                    controller.runner, "context_tokens", None)
            self._load_warning = result.get("warning") or ""
            self._cancel_idle_locked()
            return entry

    def unload(self, name=None) -> bool:
        """Unload the loaded model (or only when `name` names
        it). Returns True when a model was actually unloaded.
        A generation in flight is never yanked: the unload
        waits only a breath for the generation lock and then
        reports False, the fail-soft residency rule."""
        if not self._gen_lock.acquire(timeout=2.0):
            return False
        try:
            with self._lock:
                return self._unload_locked(name)
        finally:
            self._gen_lock.release()

    def _unload_locked(self, name=None) -> bool:
        if self._controller is None \
                or not self._controller.is_loaded:
            return False
        if name is not None and self._current_name is not None \
                and not names_match(self._current_name, name):
            return False
        self._controller.unload()
        self._current_name = None
        self._current_n_ctx = None
        self._load_warning = ""
        self._cancel_idle_locked()
        return True

    def ps(self) -> list:
        """The resident set, Ollama /api/ps-shaped: at most one
        entry {name, model, size, expires_at?}. expires_at
        rides only while an idle unload is armed, and reads
        count as no use — asking never keeps a model alive."""
        with self._lock:
            if not self.is_loaded() or self._current_name is None:
                return []
            entry = {"name": self._current_name,
                     "model": self._current_name}
            try:
                entry["size"] = int(
                    Path(self._controller.current_path).stat()
                    .st_size)
            except (OSError, TypeError):
                entry["size"] = 0
            if self._idle_deadline is not None:
                entry["expires_at"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%S.000000Z",
                    time.gmtime(self._idle_deadline))
            return [entry]

    # -- idle policy -------------------------------------------------
    def apply_keep_alive(self, keep_alive) -> None:
        """Apply one generation's keep_alive as the loaded
        model's idle policy (see parse_keep_alive)."""
        kind, seconds = parse_keep_alive(keep_alive)
        if kind == KEEP_DEFAULT:
            return
        with self._lock:
            if kind == KEEP_NOW:
                self._unload_locked()
                return
            self._cancel_idle_locked()
            if kind == KEEP_IDLE and self.is_loaded():
                name = self._current_name
                self._idle_deadline = time.time() + seconds
                timer = threading.Timer(
                    seconds, self._idle_expired, args=(name,))
                timer.daemon = True
                self._idle_timer = timer
                timer.start()

    def _cancel_idle_locked(self):
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None
        self._idle_deadline = None

    def _idle_expired(self, name):
        # The deadline passed: unload if that model is still
        # the resident one and no generation is running. A busy
        # engine simply keeps the model; the next generation's
        # own policy re-arms the timer.
        if not self._gen_lock.acquire(timeout=0):
            return
        try:
            with self._lock:
                if self._current_name == name:
                    self._unload_locked()
        finally:
            self._gen_lock.release()

    # -- show ---------------------------------------------------------
    def show_entry(self, name) -> dict:
        """What Forge knows about one model, /api/show-shaped,
        filled only with what can be read honestly: GGUF header
        facts, plus — when this model is the loaded one — the
        context it is actually running at and the loaded
        runner's real vision/tool capabilities."""
        entry = self.resolve(name)
        if entry is None:
            raise LocalEngineError(
                f"'{name}' is not on this PC yet. Open the "
                "Models window to see the models that are here.")
        facts = entry.get("facts") or {}
        arch = facts.get("architecture") or ""
        info = {"name": entry["name"], "model": entry["name"],
                "size": entry["size"]}
        if entry.get("digest"):
            info["digest"] = entry["digest"]
        details = {"format": "gguf", "family": arch,
                   "families": [arch] if arch else []}
        if facts.get("params_text"):
            details["parameter_size"] = facts["params_text"]
        if facts.get("quantization"):
            details["quantization_level"] = facts["quantization"]
        info["details"] = details
        model_info = {}
        if arch:
            model_info["general.architecture"] = arch
            if facts.get("context_length"):
                model_info[f"{arch}.context_length"] = \
                    facts["context_length"]
        info["model_info"] = model_info
        capabilities = []
        loaded = self.is_loaded() \
            and self._current_name is not None \
            and names_match(self._current_name, entry["name"])
        if loaded:
            runner = self._controller.runner
            actual_ctx = getattr(runner, "context_tokens", None)
            if actual_ctx:
                info["loaded_context_tokens"] = int(actual_ctx)
            if getattr(runner, "supports_vision", False):
                capabilities.append("vision")
            if getattr(runner, "supports_tools", False):
                capabilities.append("tools")
        else:
            # Not loaded: vision can still be answered from the
            # file itself — a projector beside it, or a vision
            # architecture. Tools stay unclaimed until a load
            # reads the model's template.
            ensure_engine_path()
            try:
                from fyrn.core import find_projector
                has_eyes = find_projector(entry["path"]) \
                    is not None
            except Exception:
                has_eyes = False
            if has_eyes or arch in _VISION_ARCHES:
                capabilities.append("vision")
        info["capabilities"] = capabilities
        return info

    # -- generation ---------------------------------------------------
    def generate_turn(self, name, turn_messages, tools=None,
                      images=None, cancel_event=None,
                      max_tokens=None, n_ctx=None,
                      keep_alive="30m") -> dict:
        """One full turn against the embedded engine: load (or
        reuse) the model through the fit check, run the
        engine's generate_turn with the client's own tools on
        offer, and apply the request's keep_alive as the idle
        policy on the way out. Returns the engine's turn dict
        {"content", "tool_calls", "stats"}.

        Generations serialize on the generation lock — the
        engine holds one model and one completion at a time.
        A cancel that lands while waiting for the lock, or
        before the call starts, raises GenerationStopped; a
        cancel inside the call is the engine's own
        GenerationCancelled, which the caller also reads as a
        stop. The client runs this on its own thread and
        heartbeats the wait (see forge/ollama_client)."""
        while not self._gen_lock.acquire(
                timeout=_HEARTBEAT_JOIN_SECONDS):
            if cancel_event is not None and cancel_event.is_set():
                raise GenerationStopped()
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise GenerationStopped()
            self.ensure_loaded(name, n_ctx=n_ctx)
            from fyrn.runner import GenerationCancelled
            runner = self._controller.runner
            try:
                result = runner.generate_turn(
                    turn_messages, tools=tools, images=images,
                    cancel_event=cancel_event,
                    max_tokens=max_tokens)
            except GenerationCancelled:
                # The engine's cancel reads as this module's
                # stop at the seam, so the client has exactly
                # one stop shape to settle.
                self.apply_keep_alive(keep_alive)
                raise GenerationStopped()
            self.apply_keep_alive(keep_alive)
            return result
        finally:
            self._gen_lock.release()


# ------------------------------------------------------------------
# The process-wide manager: one per models folder, shared by
# every client, so residency is a fact about the process.
# ------------------------------------------------------------------
_MANAGERS: dict = {}
_MANAGERS_LOCK = threading.Lock()


def shared_manager(models_dir, **kwargs) -> ModelManager:
    key = str(Path(models_dir).resolve())
    with _MANAGERS_LOCK:
        manager = _MANAGERS.get(key)
        if manager is None:
            manager = ModelManager(models_dir, **kwargs)
            _MANAGERS[key] = manager
        return manager
