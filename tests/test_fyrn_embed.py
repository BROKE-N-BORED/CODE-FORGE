"""Fyrn embed (2026-11-25): Code Forge's local engine is Fyrn's
engine, vendored in-process, with standalone Fyrn's bridge as the
priority backend when it answers on this PC.

Covered, with the engine's own FakeRunner and fake transports
throughout (no real model, no wheel, no network):

- the embedded contract: chat_stream yields the completed turn
  in the Ollama event shape (content event, tool calls in Ollama
  shape, done event with the engine's real counts), heartbeat
  events while a slow turn is in flight, a mid-turn cancel that
  settles as a clean end of stream, tools passed through to the
  engine untouched, num_ctx reaching the load, keep_alive 0
  unloading now, and plain-words errors (unknown model, fit
  refusal, images to a blind model);
- tags / ps / show equivalents from discovery + the manager;
- residency: load once, reuse, switch (unload + load), the idle
  unload timer by keep_alive value, explicit unload;
- backend priority: a Fyrn answer selects the bridge, silence /
  a real Ollama / a failed version check select the embedded
  engine, the probe runs once and re-runs after a transport
  failure, a bridge that dies mid-stream never falls back
  mid-turn, a bridge 409 surfaces Fyrn's own words, and the
  bridge payload carries think: false;
- the downloader against a scripted local source: full download
  with hash verification, resume from a .part with a Range
  request, a hash mismatch refused with the partial deleted, a
  cancel leaving a resumable partial, a complete .part going
  straight to verification, an offline failure in plain words,
  and the roster's honest no-mapping state.
"""
import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from forge import local_engine, model_download
from forge.local_engine import ModelManager
from forge.ollama_client import OllamaClient, OllamaError

local_engine.ensure_engine_path()
from fyrn.runner import FakeRunner, GenerationCancelled

GB = 1024 ** 3
PNG_1PX = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
    "Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")).decode()


def make_models_dir(testcase, names=("fake-model.gguf",)):
    tmp = tempfile.TemporaryDirectory()
    testcase.addCleanup(tmp.cleanup)
    folder = Path(tmp.name)
    for name in names:
        (folder / name).write_bytes(b"not a real gguf " * 64)
    return folder


class CountingRunner(FakeRunner):
    """FakeRunner with load/unload counters for residency tests."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.load_count = 0
        self.unload_count = 0

    def load(self, path, progress_cb=None, cancel_event=None,
             display_name=None, n_ctx=None):
        self.load_count += 1
        return super().load(path, progress_cb=progress_cb,
                            cancel_event=cancel_event,
                            display_name=display_name, n_ctx=n_ctx)

    def unload(self):
        self.unload_count += 1
        return super().unload()


class SlowRunner(FakeRunner):
    """A generate_turn that takes `delay` seconds unless the
    cancel event lands first — the heartbeat and cancel tests."""

    def __init__(self, delay=5.0, **kwargs):
        super().__init__(**kwargs)
        self.delay = delay

    def generate_turn(self, messages, tools=None, images=None,
                      cancel_event=None, max_tokens=None):
        self.last_turn_messages = messages
        self.last_turn_tools = tools
        self.last_images = images
        if cancel_event is not None:
            if cancel_event.wait(self.delay):
                raise GenerationCancelled("Generation stopped.")
        else:
            time.sleep(self.delay)
        return {"content": self.reply_text, "tool_calls": [],
                "stats": {"tokens": 3, "elapsed_s": self.delay,
                          "ttft_s": 0.1, "tokens_per_sec": 10.0}}


def make_manager(testcase, runner=None, folder=None, free=64 * GB):
    folder = folder or make_models_dir(testcase)
    runner = runner if runner is not None else CountingRunner(
        reply_text="Hello from the fake engine")
    manager = ModelManager(
        folder, store_dirs=[], runner_factory=lambda: runner,
        free_ram_fn=lambda: free)
    testcase.addCleanup(manager.unload)
    return manager, runner


def make_client(manager):
    return OllamaClient("http://127.0.0.1:11434", backend="embedded",
                        local_manager=manager)


def stream(client, model, messages, **kwargs):
    """chat_stream with the surface's required options/tools
    positionals defaulted — the tests' one door into a turn."""
    options = kwargs.pop("options", None)
    tools = kwargs.pop("tools", None)
    return list(client.chat_stream(model, messages, options,
                                   tools, **kwargs))


def user(text="Say hello"):
    return [{"role": "user", "content": text}]


class EmbeddedContractTests(unittest.TestCase):

    def test_text_turn_shape(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        events = stream(client, "fake-model", user())
        self.assertTrue(events)
        last = events[-1]
        self.assertTrue(last["done"])
        self.assertGreater(last["eval_count"], 0)
        self.assertGreater(last["eval_duration"], 0)
        contents = [e for e in events
                    if e["message"]["content"] and not e["done"]]
        self.assertEqual(len(contents), 1)
        self.assertEqual(contents[0]["message"]["content"],
                         "Hello from the fake engine")
        self.assertFalse(contents[0]["done"])

    def test_tool_turn_shape_and_passthrough(self):
        runner = CountingRunner(supports_tools=True, tool_script=[
            ("call", "run_command", {"command": "ls"}),
            ("text", "done")])
        manager, runner = make_manager(self, runner=runner)
        client = make_client(manager)
        tools = [{"type": "function", "function": {
            "name": "run_command",
            "parameters": {"type": "object", "properties": {}}}}]
        events = stream(client, "fake-model",
                        user("List the files"), tools=tools)
        self.assertTrue(events[-1]["done"])
        call_events = [e for e in events
                       if e["message"].get("tool_calls")]
        self.assertEqual(len(call_events), 1)
        self.assertEqual(call_events[0]["message"]["tool_calls"], [{
            "function": {"name": "run_command",
                         "arguments": {"command": "ls"}}}])
        # The tools list reaches the engine untouched (identity).
        self.assertIs(runner.last_turn_tools, tools)

    def test_heartbeats_while_a_slow_turn_runs(self):
        runner = SlowRunner(delay=2.6,
                            reply_text="slow answer")
        manager, runner = make_manager(self, runner=runner)
        client = make_client(manager)
        events = stream(client, "fake-model", user())
        beats = [e for e in events if not e["done"]
                 and not e["message"]["content"]]
        self.assertGreaterEqual(len(beats), 1)
        contents = [e["message"]["content"] for e in events
                    if e["message"]["content"]]
        self.assertEqual(contents, ["slow answer"])
        self.assertTrue(events[-1]["done"])

    def test_cancel_mid_turn_settles_clean(self):
        runner = SlowRunner(delay=60.0, reply_text="never said")
        manager, runner = make_manager(self, runner=runner)
        client = make_client(manager)
        cancel = threading.Event()
        timer = threading.Timer(0.4, cancel.set)
        started = time.monotonic()
        timer.start()
        try:
            events = stream(client, "fake-model", user(),
                            cancel_event=cancel)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 20)
        said = [e for e in events if e["message"]["content"]]
        self.assertEqual(said, [])

    def test_num_ctx_reaches_the_load(self):
        manager, runner = make_manager(self)
        client = make_client(manager)
        stream(client, "fake-model", user(),
               options={"num_ctx": 8192})
        self.assertEqual(runner.last_load_n_ctx, 8192)

    def test_keep_alive_zero_unloads_now(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        stream(client, "fake-model", user())
        self.assertTrue(manager.is_loaded())
        events = stream(client, "fake-model", [], keep_alive=0)
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0]["done"])
        self.assertFalse(manager.is_loaded())

    def test_turn_with_keep_alive_zero_unloads_after(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        stream(client, "fake-model", user(), keep_alive=0)
        self.assertFalse(manager.is_loaded())

    def test_unknown_model_is_a_plain_error(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        with self.assertRaises(OllamaError) as ctx:
            stream(client, "nope:1b", user())
        self.assertIn("not on this PC", str(ctx.exception))

    def test_fit_refusal_is_a_plain_error(self):
        folder = make_models_dir(self)
        manager, _runner = make_manager(self, folder=folder,
                                        free=1024)
        client = make_client(manager)
        with self.assertRaises(OllamaError) as ctx:
            stream(client, "fake-model", user())
        self.assertIn("will not fit in free RAM",
                      str(ctx.exception))
        self.assertFalse(manager.is_loaded())

    def test_images_to_a_blind_model_are_refused_plainly(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        with self.assertRaises(OllamaError) as ctx:
            stream(client, "fake-model", user("Look"),
                   images=[PNG_1PX])
        self.assertIn("cannot see images", str(ctx.exception))

    def test_tags_ps_show_equivalents(self):
        manager, _runner = make_manager(self)
        client = make_client(manager)
        tags = client.tags()
        names = [m["name"] for m in tags]
        self.assertEqual(names, ["fake-model"])
        entry = tags[0]
        self.assertEqual(entry["model"], "fake-model")
        self.assertGreater(entry["size"], 0)
        self.assertEqual(client.ps(), [])
        stream(client, "fake-model", user())
        resident = client.ps()
        self.assertEqual([m["name"] for m in resident],
                         ["fake-model"])
        self.assertGreater(resident[0]["size"], 0)
        show = client.show("fake-model")
        self.assertIsInstance(show["details"], dict)
        self.assertIsInstance(show["model_info"], dict)
        self.assertIn("capabilities", show)
        # The loaded runner's actual context rides show as
        # loaded_context_tokens (the fake runner's own pick).
        self.assertEqual(show["loaded_context_tokens"], 2048)
        # The fake file carries no GGUF header, so no TRAINED
        # context length can be read — None, honestly.
        self.assertIsNone(client.context_length("fake-model"))


class ResidencyTests(unittest.TestCase):

    def test_load_reuse_and_switch(self):
        folder = make_models_dir(self, ("model-a.gguf",
                                        "model-b.gguf"))
        manager, runner = make_manager(self, folder=folder)
        manager.ensure_loaded("model-a")
        self.assertEqual(runner.load_count, 1)
        manager.ensure_loaded("model-a")
        self.assertEqual(runner.load_count, 1)
        manager.ensure_loaded("model-b")
        self.assertEqual(runner.load_count, 2)
        self.assertEqual(runner.unload_count, 1)
        self.assertEqual(manager.ps()[0]["name"], "model-b")

    def test_idle_unload_by_keep_alive(self):
        manager, _runner = make_manager(self)
        manager.generate_turn("fake-model", user(),
                              keep_alive="1s")
        self.assertTrue(manager.is_loaded())
        deadline = time.monotonic() + 5
        while manager.is_loaded() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(manager.is_loaded())

    def test_default_keep_alive_keeps_the_model(self):
        manager, _runner = make_manager(self)
        manager.generate_turn("fake-model", user())
        time.sleep(0.3)
        self.assertTrue(manager.is_loaded())

    def test_explicit_unload(self):
        manager, _runner = make_manager(self)
        manager.ensure_loaded("fake-model")
        manager.unload()
        self.assertFalse(manager.is_loaded())
        self.assertEqual(manager.ps(), [])


# ---------------------------------------------------------- bridge fakes

class _Body:
    """A urlopen response double: bytes body, optional scripted
    line iterator, context manager, .status. read() behaves
    like a real stream — chunks, then b"" at the end."""

    def __init__(self, body=b"", lines=None, status=200):
        self._buf = io.BytesIO(body)
        self._lines = lines
        self.status = status
        self.headers = {}

    def read(self, size=-1):
        return self._buf.read(size)

    def __iter__(self):
        if self._lines is not None:
            yield from self._lines
            return
        yield from self._buf

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def close(self):
        pass


def _http_error(code, body):
    return urllib.error.HTTPError(
        "http://127.0.0.1:11434/api/chat", code, "error", {},
        io.BytesIO(body))


class BridgeDouble:
    """A scripted Fyrn bridge behind a fake urlopen. Records
    every URL asked for and every chat payload posted."""

    def __init__(self, root=b"Fyrn bridge is running.",
                 version=b'{"version": "0.11"}',
                 chat_lines=None, fail_after_first_tags=False):
        self.root = root
        self.version = version
        self.chat_lines = chat_lines or [
            b'{"message": {"role": "assistant", "content": "hi"},'
            b' "done": false}\n',
            b'{"message": {"role": "assistant", "content": ""},'
            b' "done": true, "eval_count": 2,'
            b' "eval_duration": 1000}\n']
        self.fail_after_first_tags = fail_after_first_tags
        self.urls = []
        self.payloads = []
        self._tags_served = 0

    def __call__(self, url, timeout=None):
        target = url.full_url if hasattr(url, "full_url") else url
        data = getattr(url, "data", None)
        self.urls.append(target)
        if target.endswith("/api/chat"):
            self.payloads.append(json.loads(data.decode("utf-8")))
            return _Body(lines=self.chat_lines)
        if target.endswith("/api/version"):
            if isinstance(self.version, Exception):
                raise self.version
            return _Body(self.version)
        if target.endswith("/api/tags"):
            self._tags_served += 1
            if self.fail_after_first_tags and self._tags_served > 1:
                raise urllib.error.URLError("connection refused")
            return _Body(json.dumps({"models": [
                {"name": "bridge-model", "model": "bridge-model",
                 "size": 10}]}).encode("utf-8"))
        if target.endswith("/api/ps"):
            return _Body(b'{"models": []}')
        # The root probe.
        if isinstance(self.root, Exception):
            raise self.root
        return _Body(self.root)

    def probe_count(self):
        return sum(1 for u in self.urls
                   if u.rstrip("/").endswith(":11434"))


class BackendPriorityTests(unittest.TestCase):

    def bridge_client(self, double, manager=None):
        # The client resolves urllib.request.urlopen at call
        # time (the probe included), so one patch point drives
        # every bridge call in these tests.
        patcher = mock.patch("urllib.request.urlopen", double)
        patcher.start()
        self.addCleanup(patcher.stop)
        return OllamaClient("http://127.0.0.1:11434",
                            local_manager=manager)

    def test_fyrn_answer_selects_the_bridge(self):
        double = BridgeDouble()
        client = self.bridge_client(double)
        tags = client.tags()
        self.assertEqual(tags[0]["name"], "bridge-model")
        self.assertEqual(client.backend_kind(), "bridge")
        client.ps()
        # Probed once across both calls.
        self.assertEqual(double.probe_count(), 1)

    def test_bridge_chat_streams_and_sends_think_false(self):
        double = BridgeDouble()
        client = self.bridge_client(double)
        events = stream(client, "bridge-model", user())
        self.assertEqual(events[0]["message"]["content"], "hi")
        self.assertTrue(events[-1]["done"])
        self.assertEqual(len(double.payloads), 1)
        self.assertIs(double.payloads[0]["think"], False)
        self.assertEqual(double.payloads[0]["model"],
                         "bridge-model")

    def test_real_ollama_answer_selects_embedded(self):
        double = BridgeDouble(root=b"Ollama is running",
                              version=b'{"version": "0.40.0"}')
        manager, _runner = make_manager(self)
        client = self.bridge_client(double, manager=manager)
        tags = client.tags()
        self.assertEqual([m["name"] for m in tags],
                         ["fake-model"])
        self.assertEqual(client.backend_kind(), "embedded")

    def test_silence_selects_embedded(self):
        double = BridgeDouble(
            root=urllib.error.URLError("connection refused"))
        manager, _runner = make_manager(self)
        client = self.bridge_client(double, manager=manager)
        self.assertEqual(client.backend_kind(), "embedded")

    def test_failed_version_check_selects_embedded(self):
        double = BridgeDouble(version=_http_error(404, b"no"))
        manager, _runner = make_manager(self)
        client = self.bridge_client(double, manager=manager)
        self.assertEqual(client.backend_kind(), "embedded")

    def test_reprobe_after_a_transport_failure(self):
        double = BridgeDouble(fail_after_first_tags=True)
        client = self.bridge_client(double)
        client.tags()
        with self.assertRaises(OllamaError):
            client.tags()
        double.fail_after_first_tags = False
        tags = client.tags()
        self.assertEqual(tags[0]["name"], "bridge-model")
        self.assertGreaterEqual(double.probe_count(), 2)

    def test_no_mid_turn_switch(self):
        def dying_lines():
            yield (b'{"message": {"role": "assistant",'
                   b' "content": "par"}, "done": false}\n')
            raise urllib.error.URLError("connection reset")
        double = BridgeDouble(chat_lines=dying_lines())
        manager, runner = make_manager(self)
        client = self.bridge_client(double, manager=manager)
        events = []
        with self.assertRaises(OllamaError):
            for event in client.chat_stream("bridge-model", user(),
                                            None, None):
                events.append(event)
        self.assertEqual(events[0]["message"]["content"], "par")
        # The embedded engine was never asked to redo the turn.
        self.assertIsNone(runner.last_turn_messages)
        self.assertFalse(manager.is_loaded())

    def test_bridge_409_surfaces_fyrns_own_words(self):
        double = BridgeDouble()

        def chat_409(url, timeout=None):
            target = url.full_url if hasattr(url, "full_url") else url
            if target.endswith("/api/chat"):
                raise _http_error(409, json.dumps({"error":
                    "Fyrn is busy generating in its own window. "
                    "Wait for it to finish, then ask again."}).encode())
            return double(url, timeout=timeout)
        client = self.bridge_client(chat_409)
        with self.assertRaises(OllamaError) as ctx:
            stream(client, "bridge-model", user())
        self.assertIn("busy generating", str(ctx.exception))
        self.assertIn("409", ctx.exception.raw)


# ---------------------------------------------------------- downloader

CONTENT = bytes(range(256)) * 400          # 102,400 bytes
CONTENT_SHA = hashlib.sha256(CONTENT).hexdigest()


class _DownloadResponse:
    def __init__(self, body, status=200, headers=None):
        self._buf = io.BytesIO(body)
        self.status = status
        self.headers = headers or {}

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SourceDouble:
    """A scripted download source honoring Range requests."""

    def __init__(self, content=CONTENT):
        self.content = content
        self.ranges = []

    def __call__(self, request, timeout=None):
        range_header = request.get_header("Range")
        self.ranges.append(range_header)
        if range_header:
            start = int(range_header.split("=")[1].split("-")[0])
            body = self.content[start:]
            return _DownloadResponse(body, status=206, headers={
                "Content-Length": str(len(body)),
                "Content-Range":
                    f"bytes {start}-{len(self.content) - 1}/"
                    f"{len(self.content)}"})
        return _DownloadResponse(self.content, status=200,
                                 headers={
            "Content-Length": str(len(self.content))})


DOWNLOAD_URL = "https://example.invalid/models/model.gguf"


class DownloaderTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)

    def download(self, dest_name="model.gguf", **kwargs):
        kwargs.setdefault("expected_sha256", CONTENT_SHA)
        kwargs.setdefault("expected_size", len(CONTENT))
        return model_download.download_file(
            DOWNLOAD_URL, self.folder / dest_name, **kwargs)

    def test_full_download_verifies_and_lands(self):
        source = SourceDouble()
        landed = self.download(urlopen=source)
        self.assertEqual(landed.read_bytes(), CONTENT)
        self.assertFalse((self.folder / "model.gguf.part").exists())
        self.assertEqual(source.ranges, [None])

    def test_resume_requests_the_missing_range(self):
        part = self.folder / "model.gguf.part"
        part.write_bytes(CONTENT[:40000])
        source = SourceDouble()
        landed = self.download(urlopen=source)
        self.assertEqual(source.ranges, ["bytes=40000-"])
        self.assertEqual(landed.read_bytes(), CONTENT)

    def test_hash_mismatch_is_refused_and_partial_deleted(self):
        with self.assertRaises(model_download.DownloadError) as ctx:
            self.download(expected_sha256="0" * 64,
                          urlopen=SourceDouble())
        self.assertIn("does not match", str(ctx.exception))
        self.assertFalse((self.folder / "model.gguf").exists())
        self.assertFalse((self.folder / "model.gguf.part").exists())

    def test_cancel_keeps_a_resumable_partial(self):
        cancel = threading.Event()

        class CancellingResponse(_DownloadResponse):
            def read(self, size=-1):
                if size is None or size < 0 or size > 8192:
                    size = 8192
                chunk = super().read(size)
                cancel.set()
                return chunk

        def source(request, timeout=None):
            return CancellingResponse(CONTENT, status=200,
                                      headers={"Content-Length":
                                               str(len(CONTENT))})
        with self.assertRaises(model_download.DownloadCancelled):
            self.download(cancel_event=cancel, urlopen=source)
        part = self.folder / "model.gguf.part"
        self.assertTrue(part.exists())
        self.assertGreater(part.stat().st_size, 0)
        self.assertLess(part.stat().st_size, len(CONTENT))

    def test_complete_partial_goes_straight_to_verification(self):
        (self.folder / "model.gguf.part").write_bytes(CONTENT)

        def forbidden(request, timeout=None):
            raise AssertionError("no request should be made")
        landed = self.download(urlopen=forbidden)
        self.assertEqual(landed.read_bytes(), CONTENT)

    def test_offline_is_a_plain_error(self):
        def offline(request, timeout=None):
            raise urllib.error.URLError("no route to host")
        with self.assertRaises(model_download.DownloadError) as ctx:
            self.download(urlopen=offline)
        self.assertIn("Could not reach", str(ctx.exception))

    def test_roster_has_no_invented_mappings(self):
        # Verified live during the embed build (2026-11-25): no
        # published file is byte-identical to any roster tag's
        # model file, so every roster tag honestly reports no
        # mapping until a verified one exists.
        for tag in ("maternion/minicpm5-heretic:2b",
                    "eriktonon/bonsai-2-uncensored:2b",
                    "dolphinlabs/qwen3.5-uncensored:latest"):
            self.assertIsNone(model_download.mapping_for(tag))

    def test_filename_slug_round_trip(self):
        name = model_download.filename_for_tag(
            "maternion/minicpm5-heretic:2b")
        self.assertEqual(name, "maternion_minicpm5_heretic_2b.gguf")
        self.assertEqual(model_download.tag_for_filename(name),
                         "maternion/minicpm5-heretic:2b")


class LocalEngineUnitTests(unittest.TestCase):

    def test_parse_keep_alive(self):
        parse = local_engine.parse_keep_alive
        self.assertEqual(parse(0)[0], local_engine.KEEP_NOW)
        self.assertEqual(parse("0s")[0], local_engine.KEEP_NOW)
        self.assertEqual(parse("30m"), (local_engine.KEEP_IDLE,
                                        1800.0))
        self.assertEqual(parse("5m"), (local_engine.KEEP_IDLE,
                                       300.0))
        self.assertEqual(parse("-1")[0], local_engine.KEEP_FOREVER)
        self.assertEqual(parse(None)[0], local_engine.KEEP_DEFAULT)
        self.assertEqual(parse("junk")[0],
                         local_engine.KEEP_DEFAULT)

    def test_names_match(self):
        match = local_engine.names_match
        self.assertTrue(match("qwen3:0.6b", "qwen3:0.6b"))
        self.assertTrue(match("qwen3", "qwen3:0.6b"))
        self.assertTrue(match("fake-model", "fake-model"))
        self.assertFalse(match("qwen3:4b", "qwen3:0.6b"))
        self.assertFalse(match("", "qwen3"))

    def test_turn_message_conversion(self):
        history = [
            {"role": "system", "content": "Be terse."},
            {"role": "user", "content": "Run ls"},
            {"role": "assistant", "content": "",
             "tool_calls": [{"function": {
                 "name": "run_command",
                 "arguments": '{"command": "ls"}'}}]},
            {"role": "tool", "content": "file.txt",
             "tool_name": "run_command"},
        ]
        converted = local_engine.engine_turn_messages(history)
        self.assertEqual(converted[0],
                         {"role": "system", "content": "Be terse."})
        call = converted[2]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "run_command")
        self.assertEqual(call["function"]["arguments"],
                         {"command": "ls"})
        self.assertEqual(converted[3]["role"], "tool")
        self.assertEqual(converted[3]["name"], "run_command")


if __name__ == "__main__":
    unittest.main()
