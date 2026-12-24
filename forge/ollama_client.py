"""The local-model contract client (Fyrn embed, 2026-11-25).

This module used to be Forge's Ollama HTTP client. Under the
embed order it is repurposed, not deleted: the surface its
callers know — chat_stream / tags / ps / show / context_length
/ unload_model, OllamaError, and the module helpers — is
unchanged, and the internals are the two Fyrn transports:

- the EMBEDDED engine: the Fyrn engine vendored into the app
  folder, run in-process through forge/local_engine (one
  model at a time, the fit check in front of every load,
  keep_alive as idle-unload policy). This is the default —
  a Code Forge user never installs or runs anything else.
- the FYRN BRIDGE: standalone Fyrn running beside Forge with
  its bridge on (Joshua's own machine setup). Chosen only
  when the probe in probe_bridge() answers for Fyrn exactly:
  GET / replies "Fyrn bridge is running." AND /api/version
  confirms a Fyrn version. A real Ollama answering the port
  is NOT a bridge — nothing here talks to Ollama any more.

The probe runs once before the first local use and is cached
per client; a bridge transport failure (connection refused
or closed) clears the cache so the next use re-probes, and
the failure itself surfaces in plain words for the current
call. The backend never switches mid-turn.

The embedded engine's caller-tools call (generate_turn) does
not stream: it runs on a thread and the adapter yields a
still-working heartbeat event while it is in flight, so the
worker's generation watchdog sees a live stream and the UI
shows its honest working line, then yields the completed
turn (content, then tool calls, then the done event) through
this same surface. The bridge transport streams as it
always did.
"""
from __future__ import annotations
import base64
import inspect
import ipaddress
import json
import socket
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

from . import local_engine


def ollama_url_warning(url: str) -> str | None:
    """S5 (audit S1-21): the save-time warning for a local
    engine (bridge) URL that points OFF this PC — or None when
    it does not. Every prompt, file content and image the
    agent handles is sent to whatever host this URL names, so
    a non-loopback address is a data-egress decision the owner
    should make with his eyes open. Loopback (localhost /
    127.0.0.0/8 / ::1, any scheme) is the normal setup and
    earns no warning. A malformed URL reads as non-loopback
    (warn) — this helper never blocks; other validation owns
    that. (The name predates the embed: the setting it guards
    is still stored as the bridge URL.)"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        scheme = (parsed.scheme or "").lower()
    except Exception:
        host, scheme = "", ""
    if host:
        if host == "localhost" or host.endswith(".localhost"):
            return None
        try:
            if ipaddress.ip_address(host).is_loopback:
                return None
        except ValueError:
            pass
    if scheme == "http":
        return (f"The local engine URL '{url}' points at another machine "
                "over plain http: every prompt, file content and "
                "image the agent handles will be sent there "
                "unencrypted, and its answers will be trusted as "
                "the model. The default (http://127.0.0.1:11434) "
                "keeps everything on this PC.")
    return (f"The local engine URL '{url}' points at another machine: "
            "every prompt, file content and image the agent handles "
            "will be sent there, and its answers will be trusted "
            "as the model. The default (http://127.0.0.1:11434) "
            "keeps everything on this PC.")


class OllamaError(RuntimeError):
    def __init__(self, message: str, raw: str | None = None):
        super().__init__(message)
        self.raw = raw


# Note 26: some models' chat templates (multi-step tool templates) raise
# "No user query found in messages" when the payload carries no user-role
# message — possible with restored/forked conversation shapes. Two layers:
# ensure_user_message guarantees the shape at the single choke point every
# caller passes through (the last-resort backstop), and normalize_history
# repairs stored histories at load time so the guarantee holds by
# construction before a worker ever sees them.
SYNTHETIC_USER = "Continue."


def _has_user_message(messages: list[dict]) -> bool:
    return any(m.get("role") == "user" and str(m.get("content") or "").strip()
               for m in messages)


def _insert_synthetic_user(messages: list[dict]) -> list[dict]:
    """Copy of messages with the synthetic user message placed after any
    leading system messages."""
    out = list(messages)
    idx = 0
    while idx < len(out) and out[idx].get("role") == "system":
        idx += 1
    out.insert(idx, {"role": "user", "content": SYNTHETIC_USER})
    return out


def ensure_user_message(messages: list[dict]) -> list[dict]:
    """Return messages unchanged when a user message with content exists;
    otherwise return a copy with a minimal user message inserted after any
    leading system messages."""
    if _has_user_message(messages):
        return messages
    return _insert_synthetic_user(messages)


REPAIR_INSERTED_USER = "inserted synthetic user message"
REPAIR_DROPPED_ORPHAN_TOOL = "dropped orphan tool message"

# Sweep R143: a non-streaming response is read under a hard ceiling.
# The base_url is configurable, so a malfunctioning or hostile server
# must not be able to pour an unbounded body into RAM on an 8 GB box.
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def _read_json(response):
    """json.loads of a response body, read under the size ceiling.
    The read LOOPS: one read() is never promised to return the whole
    body (a chunked response may hand it over in pieces), so chunks
    accumulate until EOF, and the ceiling is judged on the true
    total. A response object whose read() takes no size at all (the
    test doubles') is read whole and judged the same way."""
    try:
        first = response.read(262144)
    except TypeError:
        raw = response.read()
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise OllamaError("The local engine's response was too large to load.")
        return json.loads(raw.decode("utf-8"))
    chunks = [first]
    total = len(first)
    while True:
        chunk = response.read(262144)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_RESPONSE_BYTES:
            raise OllamaError("The local engine's response was too large to load.")
        chunks.append(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


def _read_body(response, limit=65536):
    """A response body as text, read under a ceiling, for the
    small answers (the bridge probe). A read() that takes no
    size (the test doubles') is read whole and judged the
    same way."""
    try:
        raw = response.read(limit)
    except TypeError:
        raw = response.read()
    if isinstance(raw, str):
        return raw
    return (raw or b"").decode("utf-8", "replace")


def _response_socket(response):
    """The live socket under a urllib streaming response, or None.
    urlopen returns the HTTPResponse itself for http(s): its fp is a
    BufferedReader over a SocketIO over the socket; wrappers chain
    through .fp, so walk a few levels (fp / raw / _sock) and take the
    first real socket. Test doubles and exotic wrappers simply have
    no chain to walk and yield None."""
    obj = response
    for _ in range(6):
        if obj is None:
            return None
        if hasattr(obj, "shutdown") and hasattr(obj, "recv"):
            return obj
        sock = getattr(obj, "_sock", None)
        if sock is not None and hasattr(sock, "shutdown"):
            return sock
        obj = getattr(obj, "fp", None) or getattr(obj, "raw", None)
    return None


def force_close_response(response):
    """Break a blocked streaming read on `response` from another
    thread (sweep R4). A bare response.close() is NOT the mechanism
    for a real response: the buffered reader's close waits behind the
    very read it is meant to interrupt. Shutting the socket down
    makes the blocked read return at once and the iteration end as a
    clean EOF (probed on CPython 3.12 against a stalled local
    server); the reader's own cleanup then finishes normally, so
    close() is deliberately not called afterwards on that path. Only
    when no socket is reachable (test doubles, exotic wrappers) fall
    back to close()."""
    sock = _response_socket(response)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            sock.close()
        except Exception:
            pass
        return
    try:
        response.close()
    except Exception:
        pass


class CancelWatch:
    """Bridges a threading.Event to one live streaming response
    (sweep R4): when the event fires, the response is force-closed
    so a read blocked on a stalled stream breaks immediately and the
    stream ends as a clean EOF — the consumer's own per-event cancel
    checks then settle the turn exactly as they do for a cancel seen
    between events. One watch per stream; release() stands it down
    when the stream ends on its own."""

    def __init__(self, cancel_event):
        self._event = cancel_event
        self._response = None
        self._lock = threading.Lock()
        self._released = False
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="forge-cancel-watch")
        self._thread.start()

    def register(self, response):
        """Hand the watch its live response. A cancel that already
        fired closes it on the spot — the event may have been set
        while the request was still opening, before there was a
        response to close."""
        with self._lock:
            if self._released:
                return
            self._response = response
            fired = self._event.is_set()
        if fired:
            force_close_response(response)

    def release(self):
        """The stream is over; the watch stands down and forgets the
        response (the watcher thread exits on its next poll)."""
        with self._lock:
            self._released = True
            self._response = None

    def _run(self):
        while not self._released:
            if self._event.wait(0.25):
                break
        with self._lock:
            response = None if self._released else self._response
        if response is not None and self._event.is_set():
            force_close_response(response)


def client_accepts_cancel(client) -> bool:
    """True when the client's chat_stream takes the cancel_event
    kwarg (sweep R4). Callers pass the event ONLY to clients that
    accept it: the seam has many consumers and test doubles with the
    fixed pre-R4 signature, and an unexpected kwarg would raise
    TypeError in every one of them. A **kwargs parameter counts — it
    accepts the kwarg by construction. Anything uninspectable reads
    as legacy."""
    try:
        params = inspect.signature(client.chat_stream).parameters
    except (TypeError, ValueError, AttributeError):
        return False
    if "cancel_event" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD
               for p in params.values())


def normalize_history(messages: list[dict]) -> tuple[list[dict], list[str]]:
    """Note 26, load-time half: repair a STORED history's template-breaking
    shapes before a worker runs with it. Conservative — only two repairs:

    1. No content-bearing user message anywhere -> the synthetic user
       message is inserted after any leading system messages (the same
       one ensure_user_message uses — one implementation, two doors).
    2. Orphan tool messages — a "tool"-role message positioned before
       the first assistant message carrying tool_calls (e.g. a history
       restored mid-turn, its head a dangling tool result) -> dropped.
       Tool messages after an assistant tool_call are untouched.

    Nothing is reordered, trimmed, or edited. A healthy history comes
    back as the SAME list object with repairs == []. The input list is
    never mutated; whether the stored record on disk changes is the
    caller's business — this shapes the in-memory copy only."""
    repairs: list[str] = []
    out: list[dict] = []
    seen_tool_calls = False
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            seen_tool_calls = True
        elif m.get("role") == "tool" and not seen_tool_calls:
            repairs.append(REPAIR_DROPPED_ORPHAN_TOOL)
            continue
        out.append(m)
    if not _has_user_message(out):
        out = _insert_synthetic_user(out)
        repairs.append(REPAIR_INSERTED_USER)
    if not repairs:
        return messages, repairs
    return out, repairs


_TEMPLATE_MARKERS = ("jinja", "template", "no user query")

# StartFix (owner-PC find, 2026-11-11): Ollama refusing a generation
# with HTTP 500 "timed out waiting for llama-server to start" meant it
# gave up waiting for the model's runner process to come up. That
# failure belonged to the retired Ollama transport — the Fyrn bridge
# loads in-process and never starts a runner — so the one automatic
# retry it earned is gone with the transport. The marker, the plain
# message, and the log line stay as shared vocabulary: forge.providers
# (untouched by the embed) still maps a provider error carrying this
# text to the same plain line in its error scrubber.
LLAMA_START_TIMEOUT_MARKER = "timed out waiting for llama-server to start"

START_TIMEOUT_MESSAGE = (
    "Ollama couldn't start the model in time. On a hard-drive "
    "machine this usually means the disk was busy loading or "
    "swapping models. Nothing was lost — send the message again. "
    "The raw error is kept in the session log.")

START_RETRY_LOG_LINE = "Model start timed out — retrying once"


def llama_start_timeout(detail: str) -> bool:
    """True when an error body is the (retired) llama-server start
    timeout — the old server's own wording, matched on the body
    text. Kept for the provider error scrubber's mapping."""
    return LLAMA_START_TIMEOUT_MARKER in (detail or "").lower()


def friendly_http_error(code: int, detail: str) -> str | None:
    """Note 26: a template-rejection 500 becomes one plain-language line
    for the owner; the raw body rides along on OllamaError.raw so the
    worker can keep it in the session log for diagnosis."""
    if code < 500:
        return None
    if llama_start_timeout(detail):
        return START_TIMEOUT_MESSAGE
    low = (detail or "").lower()
    if any(marker in low for marker in _TEMPLATE_MARKERS):
        return ("The model's chat template rejected this conversation's shape "
                "(the local engine returned HTTP 500) — nothing was lost. "
                "Send any message to continue, or start a new conversation. "
                "The raw error is kept in the session log.")
    return None


def _strip_thought_signatures(messages):
    """Gemini thought signatures ride the internal tool-call shape
    as function.thought_signature so Gemini replays can reattach
    them — but this client hands its messages to the local engine
    verbatim, so the Gemini-only key must not leak into a local
    request (Groq/EXAONE rebuild their calls from name+args and
    never see it; only this verbatim path needs the strip).
    Returns the list unchanged when no call carries one (the
    common path); otherwise a copy with the key dropped from
    every function dict. The caller's messages are never mutated
    (same rule as the images copy in chat_stream)."""
    out = None
    for idx, message in enumerate(messages or []):
        calls = message.get("tool_calls") \
            if isinstance(message, dict) else None
        if not calls:
            continue
        changed = False
        new_calls = []
        for call in calls:
            fn = (call or {}).get("function") or {}
            if isinstance(fn, dict) and "thought_signature" in fn:
                changed = True
                new_calls.append({
                    **call,
                    "function": {k: v for k, v in fn.items()
                                 if k != "thought_signature"}})
            else:
                new_calls.append(call)
        if changed:
            if out is None:
                out = list(messages)
            out[idx] = {**message, "tool_calls": new_calls}
    return out if out is not None else messages


# ------------------------------------------------------------------
# The bridge probe (brief section 5)
# ------------------------------------------------------------------
BRIDGE_ROOT_TEXT = "Fyrn bridge is running."


def probe_bridge(base_url: str, timeout: float = 1.5,
                 urlopen=None) -> bool:
    """True only when the server at base_url is Fyrn's bridge:
    GET / answers the exact plain text "Fyrn bridge is
    running." AND GET /api/version confirms a Fyrn version (a
    non-empty version string of Fyrn's own — the root text is
    the discriminator, since Ollama's own root answers
    differently). Silence, a timeout, a non-Fyrn answer, and a
    real Ollama all read as "no bridge" — the embedded engine
    is used instead. Never raises."""
    open_url = urlopen or urllib.request.urlopen
    base = str(base_url or "").rstrip("/")
    try:
        request = urllib.request.Request(base + "/")
        with open_url(request, timeout=timeout) as response:
            body = _read_body(response)
    except Exception:
        return False
    if body.strip() != BRIDGE_ROOT_TEXT:
        return False
    try:
        request = urllib.request.Request(base + "/api/version")
        with open_url(request, timeout=timeout) as response:
            data = _read_json(response)
    except Exception:
        return False
    version = data.get("version") if isinstance(data, dict) else None
    return isinstance(version, str) and bool(version.strip())


def local_engine_status(base_url: str = "http://127.0.0.1:11434") -> str:
    """One plain line about the local engine's state, for the
    debug log's service check: the bridge when Fyrn answers,
    otherwise the built-in engine's own readiness (its modules
    import, wheel and all)."""
    if probe_bridge(base_url):
        return f"Fyrn bridge answering at {base_url}"
    try:
        local_engine.ensure_engine_path()
        import fyrn.core  # noqa: F401
        import llama_cpp  # noqa: F401
        return ("Built-in engine ready: no Fyrn bridge "
                "answered, so the engine inside Code Forge is "
                "in charge.")
    except Exception as exc:
        return (f"Built-in engine NOT ready ({exc}). Run the "
                "Code Forge installer again; it puts the "
                "engine in place and checks it by importing it.")


# ------------------------------------------------------------------
# The contract client
# ------------------------------------------------------------------
_HEARTBEAT_SECONDS = 1.0

_BRIDGE_DOWN_CHAT = (
    "The Fyrn bridge stopped answering, so this message "
    "could not be sent. Nothing was lost: the built-in "
    "engine will be used from the next message, or start "
    "Fyrn and send again.")


class OllamaClient:
    """The local-model client with its historical surface and
    the two Fyrn transports inside. The class name stays: the
    worker, the bench, the council seats, and the provider
    facade all type against it, and none of them changed.

    base_url is the BRIDGE address (the settings' stored URL;
    standalone Fyrn listens on 11434 when its bridge is on).
    models_dir is Forge's app-data models folder for the
    embedded engine; local_manager and backend are seams —
    tests hand in a manager over a fake runner and pin the
    backend instead of probing a real port."""

    def __init__(self, base_url: str = "http://127.0.0.1:11434",
                 timeout: int = 1800, models_dir=None,
                 local_manager=None, backend: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.models_dir = (Path(models_dir) if models_dir
                           else local_engine.default_models_dir())
        self._manager = local_manager
        self._backend = backend
        self._backend_forced = backend is not None
        # Dynamic context windows (2026-11-10): per-model context
        # lengths resolved from show data, cached for the session —
        # a show call per turn would be far too much, and a model's
        # trained window does not change under a running app. A
        # cached None (unresolvable) is also kept: keyed by model
        # name, so switching models is the only invalidation.
        self._context_lengths: dict = {}

    # -- backend selection ---------------------------------------
    def _resolve_backend(self) -> str:
        """The session's backend, probed once before first
        local use (brief section 5): "bridge" only when the
        probe answers for Fyrn exactly; "embedded" otherwise.
        A bridge transport failure clears the cached answer so
        the next use re-probes — the failure itself is
        reported by the call that met it, and the backend
        never switches mid-turn."""
        if self._backend is None:
            self._backend = "bridge" if probe_bridge(
                self.base_url) else "embedded"
        return self._backend

    def backend_kind(self) -> str:
        """Which transport is in charge ("bridge" / "embedded"),
        resolving the probe if this client has not used the
        local path yet. The window's connection lamp reads it."""
        return self._resolve_backend()

    def _note_bridge_failure(self):
        if not self._backend_forced:
            self._backend = None

    def _local_manager(self):
        if self._manager is None:
            self._manager = local_engine.shared_manager(
                self.models_dir)
        return self._manager

    # -- bridge HTTP plumbing --------------------------------------
    def _bridge_json(self, path, timeout=8, payload=None):
        """One JSON round-trip against the bridge. HTTP errors
        become the bridge's own plain words (its error text,
        with the raw body preserved); transport failures mark
        the backend stale and say so plainly."""
        if payload is None:
            request = urllib.request.Request(self.base_url + path)
        else:
            request = urllib.request.Request(
                self.base_url + path,
                data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json"},
                method="POST")
        try:
            with urllib.request.urlopen(request,
                                        timeout=timeout) as response:
                return _read_json(response)
        except urllib.error.HTTPError as exc:
            raise self._bridge_http_error(exc) from exc
        except Exception as exc:
            self._note_bridge_failure()
            raise OllamaError(
                "The Fyrn bridge stopped answering. The "
                "built-in engine will be used from the next "
                f"try. ({exc})") from exc

    def _bridge_http_error(self, exc) -> OllamaError:
        """A bridge HTTP error in plain words: Fyrn's own error
        text when it sent one ({"error": "..."} — busy 409s,
        fit refusals, cannot-see-pictures 400s are all written
        plainly by the bridge), the shared friendly mapping
        when it applies, else the status line. The raw body
        always rides along for the session log."""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:
            detail = ""
        friendly = friendly_http_error(exc.code, detail)
        if friendly:
            return OllamaError(friendly,
                               raw=f"HTTP {exc.code}: {detail}")
        text = ""
        try:
            parsed = json.loads(detail)
            if isinstance(parsed, dict) \
                    and isinstance(parsed.get("error"), str):
                text = parsed["error"].strip()
        except (ValueError, TypeError):
            text = ""
        if not text:
            text = (f"The Fyrn bridge returned HTTP {exc.code}: "
                    f"{detail.strip() or 'no details'}")
        return OllamaError(text, raw=f"HTTP {exc.code}: {detail}")

    # -- the surface -------------------------------------------------
    def tags(self):
        """The models the local path can pick: the bridge's
        list when Fyrn is in charge, else the embedded
        discovery (models folder first, then the Ollama
        store's already-downloaded models)."""
        if self._resolve_backend() == "bridge":
            data = self._bridge_json("/api/tags", timeout=8)
            if not isinstance(data, dict):
                return []
            return data.get("models", [])
        manager = self._local_manager()
        try:
            entries = manager.list_models()
        except local_engine.LocalEngineError as exc:
            raise OllamaError(str(exc)) from exc
        out = []
        for entry in entries:
            item = {"name": entry["name"], "model": entry["name"],
                    "size": entry["size"]}
            if entry.get("digest"):
                item["digest"] = entry["digest"]
            out.append(item)
        return out

    def ps(self):
        """The models currently held in RAM, each a dict with
        name / size (bytes) / expires_at. Residency is a
        convenience surface for the owner, never an error path:
        any failure returns []. Bridge mode asks the bridge;
        embedded mode reads the ModelManager."""
        if self._resolve_backend() == "bridge":
            try:
                data = self._bridge_json("/api/ps", timeout=3)
            except Exception:
                return []
            if not isinstance(data, dict):
                return []
            return [m for m in data.get("models", [])
                    if isinstance(m, dict)]
        try:
            return self._local_manager().ps()
        except Exception:
            return []

    def unload_model(self, model: str) -> bool:
        """Unload one resident model. Returns True when the
        unload was actually requested of the engine in charge;
        any failure returns False — residency management must
        never break a generation. Bridge mode uses the
        bridge's keep_alive-0 idiom on /api/generate; embedded
        mode unloads through the ModelManager."""
        if self._resolve_backend() == "bridge":
            data = json.dumps(
                {"model": model, "keep_alive": 0}).encode()
            request = urllib.request.Request(
                self.base_url + "/api/generate", data=data,
                headers={"Content-Type": "application/json"},
                method="POST")
            try:
                with urllib.request.urlopen(
                        request, timeout=8) as response:
                    response.read()
                return True
            except Exception:
                self._note_bridge_failure()
                return False
        try:
            return bool(self._local_manager().unload(model))
        except Exception:
            return False

    def show(self, model: str):
        """What the engine in charge knows about one model,
        /api/show-shaped. Bridge mode asks the bridge; embedded
        mode answers from the model's own GGUF header facts
        (plus the live runner's capabilities when this model
        is the loaded one)."""
        if self._resolve_backend() == "bridge":
            try:
                return self._bridge_json(
                    "/api/show", timeout=15,
                    payload={"model": model})
            except OllamaError:
                raise
            except Exception as exc:
                raise OllamaError(
                    f"Unable to inspect model '{model}': {exc}"
                ) from exc
        try:
            return self._local_manager().show_entry(model)
        except local_engine.LocalEngineError as exc:
            raise OllamaError(str(exc)) from exc

    def context_length(self, model: str):
        """The model's trained context length in tokens, from
        show's model_info ("<arch>.context_length"), or None
        when no source states one (model missing, junk data).
        Never raises — context budgeting treats None as "fall
        back to the owner's num_ctx setting", and a resolution
        failure must never break a turn. Resolved lazily and
        cached per model name for the life of this client."""
        key = str(model or "")
        if key in self._context_lengths:
            return self._context_lengths[key]
        found = None
        try:
            data = self.show(model)
        except Exception:
            data = None
        if isinstance(data, dict):
            info = data.get("model_info")
            candidates = []
            if isinstance(info, dict):
                for name, value in info.items():
                    if name == "context_length" or \
                            str(name).endswith(".context_length"):
                        candidates.append(value)
            candidates.append(data.get("context_length"))
            for value in candidates:
                if isinstance(value, bool):
                    continue
                if isinstance(value, int) and value > 0:
                    found = value
                    break
                if isinstance(value, float) and value > 0 \
                        and float(value).is_integer():
                    found = int(value)
                    break
        self._context_lengths[key] = found
        return found

    # -- chat ---------------------------------------------------------
    def chat_stream(self, model: str, messages: list[dict],
                    options: dict, tools: list[dict],
                    images: list[str] | None = None,
                    keep_alive: str = "30m", cancel_event=None):
        """One streamed generation, the surface every caller
        knows. An empty conversation carrying keep_alive 0 is
        the unload idiom, not a generation (the bridge reads
        the same shape the same way): the named model unloads
        and one done event answers."""
        if not messages and local_engine.parse_keep_alive(
                keep_alive)[0] == local_engine.KEEP_NOW:
            self.unload_model(model)
            yield {"message": {"role": "assistant", "content": ""},
                   "done": True}
            return
        if self._resolve_backend() == "bridge":
            yield from self._bridge_chat_stream(
                model, messages, options, tools, images,
                keep_alive, cancel_event)
        else:
            yield from self._embedded_chat_stream(
                model, messages, options, tools, images,
                keep_alive, cancel_event)

    def _bridge_chat_stream(self, model, messages, options, tools,
                            images, keep_alive, cancel_event):
        messages = ensure_user_message(messages)
        # Sweep R135: the images ride on COPIES — the caller's
        # stored history must never gain an images key that
        # would be re-sent on every later turn.
        if images and messages:
            messages = [dict(m) for m in messages]
            messages[-1] = {**messages[-1], "images": images}
        # "think" is a TOP-LEVEL /api/chat field, not an options
        # entry (the 2026-11-19 speed fix): thinking models
        # otherwise default to a long hidden reasoning pass
        # before a single visible token. The bridge transport
        # keeps sending it; the embedded engine has no think
        # flag and never sees it.
        payload = {"model": model,
                   "messages": _strip_thought_signatures(messages),
                   "stream": True, "options": options,
                   "tools": tools, "keep_alive": keep_alive,
                   "think": False}
        # Study item M1 (stable-prefix discipline): sort_keys
        # makes the request bytes a pure function of the
        # request's meaning, so the engine's prefix reuse is
        # never lost on key order alone.
        request = urllib.request.Request(
            self.base_url + "/api/chat",
            data=json.dumps(payload, sort_keys=True).encode(),
            headers={"Content-Type": "application/json"},
            method="POST")
        # Sweep R4: with a cancel event, a watch force-closes
        # the live response the moment the event fires, so a
        # stream that stalls mid-generation still stops at
        # once. The bridge reads a disconnect as a stop, the
        # same as the old server did.
        watch = CancelWatch(cancel_event) \
            if cancel_event is not None else None
        try:
            with urllib.request.urlopen(
                    request, timeout=self.timeout) as response:
                if watch is not None:
                    watch.register(response)
                for raw in response:
                    if raw.strip():
                        yield json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise self._bridge_http_error(exc) from exc
        except Exception as exc:
            # Sweep R4: a read broken by the cancel watch is a
            # clean end-of-stream, not a failure.
            if cancel_event is not None and cancel_event.is_set():
                return
            self._note_bridge_failure()
            raise OllamaError(_BRIDGE_DOWN_CHAT) from exc
        finally:
            if watch is not None:
                watch.release()

    def _embedded_chat_stream(self, model, messages, options,
                              tools, images, keep_alive,
                              cancel_event):
        """The embedded turn: the engine's generate_turn does
        not stream, so it runs on its own thread while this
        generator yields a still-working heartbeat event once
        a second — the worker's watchdog sees a live stream,
        its progress line keeps honest company (~0 tokens
        until the turn lands is the truth of what has
        arrived), and a cancel is noticed within the second.
        The completed turn then yields as one content event
        (with any tool calls), then the done event carrying
        the engine's real token count and timing."""
        messages = ensure_user_message(messages)
        manager = self._local_manager()
        turn_messages = local_engine.engine_turn_messages(
            _strip_thought_signatures(messages))
        try:
            tool_defs = local_engine.validated_tools(tools)
        except local_engine.LocalEngineError as exc:
            raise OllamaError(str(exc)) from exc
        image_paths, temp_paths = self._embedded_images(images)
        options = options or {}
        max_tokens = options.get("num_predict")
        if not (isinstance(max_tokens, int)
                and not isinstance(max_tokens, bool)
                and max_tokens > 0):
            max_tokens = None
        n_ctx = options.get("num_ctx")
        if not (isinstance(n_ctx, int)
                and not isinstance(n_ctx, bool) and n_ctx > 0):
            n_ctx = None
        box: dict = {}

        def work():
            try:
                box["result"] = manager.generate_turn(
                    model, turn_messages, tools=tool_defs,
                    images=image_paths or None,
                    cancel_event=cancel_event,
                    max_tokens=max_tokens, n_ctx=n_ctx,
                    keep_alive=keep_alive)
            except BaseException as exc:  # ferried to the caller
                box["error"] = exc

        thread = threading.Thread(
            target=work, daemon=True, name="forge-engine-turn")
        thread.start()
        try:
            while thread.is_alive():
                thread.join(_HEARTBEAT_SECONDS)
                if not thread.is_alive():
                    break
                if cancel_event is not None \
                        and cancel_event.is_set():
                    # The engine call holds the same event and
                    # stops itself; give it a breath to settle,
                    # then end the stream the way a stopped
                    # stream has always settled — cleanly,
                    # with whatever partial text already went
                    # out standing.
                    thread.join(2.0)
                    return
                yield {"message": {"role": "assistant",
                                   "content": ""},
                       "done": False}
        finally:
            self._cleanup_temp_images(temp_paths, thread)
        if "error" in box:
            exc = box["error"]
            if isinstance(exc, local_engine.GenerationStopped):
                return
            if isinstance(exc, local_engine.LocalEngineError):
                raise OllamaError(str(exc)) from exc
            if isinstance(exc, OllamaError):
                raise exc
            # The engine's own errors (RunnerError and friends)
            # are written in plain words already.
            raise OllamaError(str(exc)) from exc
        result = box.get("result") or {}
        content = result.get("content") or ""
        calls = [{"function": {
            "name": call.get("name") or "",
            "arguments": call.get("arguments") or {}}}
            for call in result.get("tool_calls") or []
            if isinstance(call, dict)]
        if content or calls:
            event = {"message": {"role": "assistant",
                                 "content": content},
                     "done": False}
            if calls:
                event["message"]["tool_calls"] = calls
            yield event
        stats = result.get("stats") or {}
        done = {"message": {"role": "assistant", "content": ""},
                "done": True}
        tokens = stats.get("tokens")
        if isinstance(tokens, (int, float)) \
                and not isinstance(tokens, bool):
            done["eval_count"] = int(tokens)
        elapsed = stats.get("elapsed_s")
        if isinstance(elapsed, (int, float)) \
                and not isinstance(elapsed, bool) and elapsed > 0:
            done["eval_duration"] = int(elapsed * 1_000_000_000)
        yield done

    # -- embedded images ----------------------------------------------
    def _embedded_images(self, images):
        """The chat_stream images argument in the engine's
        shape: a list of image FILE PATHS. A value that is an
        existing file passes straight through; a base64 value
        (the bridge's wire shape) is decoded to a temp file
        for the one turn, the way the bridge itself handles
        it, and deleted when the turn ends. Anything else is
        a plain refusal before anything is sent."""
        paths, temps = [], []
        for item in images or []:
            if isinstance(item, str) and Path(item).is_file():
                paths.append(item)
                continue
            data = None
            if isinstance(item, str):
                text = item.strip()
                if text.startswith("data:") and "," in text:
                    text = text.split(",", 1)[1]
                try:
                    data = base64.b64decode(text, validate=True)
                except Exception:
                    data = None
            if data is None or not (
                    data.startswith(b"\x89PNG")
                    or data.startswith(b"\xff\xd8")):
                raise OllamaError(
                    "That picture could not be read, so the "
                    "message was not sent. Attach a PNG or JPEG "
                    "picture and try again.")
            suffix = ".png" if data.startswith(b"\x89PNG") \
                else ".jpg"
            handle = tempfile.NamedTemporaryFile(
                prefix="forge-image-", suffix=suffix,
                delete=False)
            try:
                handle.write(data)
            finally:
                handle.close()
            temps.append(handle.name)
            paths.append(handle.name)
        return paths, temps

    @staticmethod
    def _cleanup_temp_images(temp_paths, thread):
        """Delete the turn's decoded-image temp files once the
        engine thread is done with them; when the stream was
        abandoned mid-turn (a cancel), a daemon sweeper waits
        for the thread first."""
        if not temp_paths:
            return

        def sweep():
            thread.join()
            for path in temp_paths:
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass

        if thread.is_alive():
            threading.Thread(target=sweep, daemon=True,
                             name="forge-image-sweep").start()
        else:
            sweep()
