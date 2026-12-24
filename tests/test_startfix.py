"""The llama-server start-timeout fix, after the Fyrn embed
(2026-11-25): the retry is RETIRED, and these tests pin what
replaced it.

History: on the owner's PC (2026-11-11) a Research turn died with
a raw "Ollama returned HTTP 500: timed out waiting for
llama-server to start" — Ollama's runner process had failed to
start in time, so OllamaClient.chat_stream retried that one
error exactly once, filed a session-log line through a hook, and
surfaced one plain message with the raw body preserved.

The embed removes the failure mode itself: there is no runner
process to start. The local engine runs in-process (a load
either fits or is refused in plain words before it starts), and
the bridge transport talks to Fyrn, whose 500s are fit refusals
and broken files — errors a blind retry cannot fix and must
never hide. So:

- a bridge 500 is raised ONCE, plainly: the shared friendly
  mapping still turns the old start-timeout body into the plain
  START_TIMEOUT_MESSAGE (the ProviderClient facade's error
  scrubber keeps mapping the same text to the same words for
  provider errors), Fyrn's own error text surfaces as-is
  otherwise, and the raw body rides on OllamaError.raw either
  way (the worker files it as ollama_raw_error);
- the client carries no start-retry hook or delay any more —
  the worker wires its hook only under hasattr, so nothing is
  wired, and no model_start_retry line is ever filed;
- every other behavior is unchanged: a chunk already seen is
  never replayed, the Note 26 template wording survives, and a
  mid-stream failure surfaces once.

Offline: a scripted urllib.request.urlopen transport that
answers the client's backend probe as Fyrn (the only HTTP
transport the embed has), like test_providers_ratelimit.py.
"""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from forge.ollama_client import (START_RETRY_LOG_LINE,
                                 START_TIMEOUT_MESSAGE, OllamaClient,
                                 OllamaError, friendly_http_error,
                                 llama_start_timeout)
from forge.providers import ProviderClient

START_BODY = json.dumps(
    {"error": "timed out waiting for llama-server to start - "})
OTHER_500_BODY = json.dumps({"error": "the disk is on fire"})
TEMPLATE_500_BODY = json.dumps(
    {"error": "jinja template exception: no user query found"})
MSGS = [{"role": "user", "content": "hi"}]
MODEL = "maternion/minicpm5-heretic:2b"


def _http_error(code, body):
    return urllib.error.HTTPError(
        "http://127.0.0.1:11434/api/chat", code, "error", None,
        io.BytesIO(body.encode("utf-8")))


def _chunk_line(text):
    return (json.dumps({"message": {"role": "assistant", "content": text},
                        "done": False}) + "\n").encode("utf-8")


def _done_line():
    return (json.dumps({"message": {"role": "assistant", "content": ""},
                        "done": True, "prompt_eval_count": 5,
                        "eval_count": 2}) + "\n").encode("utf-8")


class _ProbeResponse:
    """A urlopen result for the probe's small reads: read()
    under a size, context manager."""

    def __init__(self, body):
        self._buf = io.BytesIO(body)

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _StreamResponse:
    """A urlopen result: context manager + NDJSON line iterator,
    optionally raising a scripted error after its lines."""

    def __init__(self, lines, error=None):
        self._lines = lines
        self._error = error

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for line in self._lines:
            yield line
        if self._error is not None:
            raise self._error


class _ScriptedTransport:
    """urlopen replacement: the backend probe is answered as
    Fyrn (root text + version), and /api/chat plays a fixed
    list of behaviors: ("error", code, body) raises at open;
    ("stream", [chunks]) streams; ("stream_error", [chunks],
    code, body) streams then raises mid-iteration. chat_calls
    counts only the /api/chat attempts — the number the
    no-retry contract pins."""

    def __init__(self, behaviors):
        self.behaviors = list(behaviors)
        self.chat_calls = 0

    def __call__(self, request, timeout=None):
        url = getattr(request, "full_url", request)
        if url.endswith("/api/version"):
            return _ProbeResponse(b'{"version": "0.11"}')
        if url.endswith("/api/chat"):
            self.chat_calls += 1
            behavior = (self.behaviors.pop(0)
                        if len(self.behaviors) > 1
                        else self.behaviors[0])
            kind = behavior[0]
            if kind == "error":
                raise _http_error(behavior[1], behavior[2])
            if kind == "stream":
                return _StreamResponse(
                    [_chunk_line(c) for c in behavior[1]]
                    + [_done_line()])
            if kind == "stream_error":
                return _StreamResponse(
                    [_chunk_line(c) for c in behavior[1]],
                    error=_http_error(behavior[2], behavior[3]))
            raise AssertionError(f"unknown behavior {kind!r}")
        # The root probe.
        return _ProbeResponse(b"Fyrn bridge is running.")


def _client():
    return OllamaClient("http://127.0.0.1:11434")


def _run(client, transport):
    with mock.patch.object(urllib.request, "urlopen", transport):
        return list(client.chat_stream(MODEL, MSGS, {}, []))


def _content(events):
    return "".join(e.get("message", {}).get("content", "")
                   for e in events)


class StartFixClientTests(unittest.TestCase):

    def test_bridge_500_raised_once_plain_message_raw_preserved(self):
        client = _client()
        transport = _ScriptedTransport([
            ("error", 500, START_BODY),
            ("stream", ["Hello", " world"]),
        ])
        with self.assertRaises(OllamaError) as ctx:
            _run(client, transport)
        # The friendly mapping still gives the plain line, the
        # raw body is preserved — and there was NO second
        # attempt behind the owner's back: exactly one call.
        self.assertEqual(str(ctx.exception), START_TIMEOUT_MESSAGE)
        self.assertEqual(ctx.exception.raw, f"HTTP 500: {START_BODY}")
        self.assertEqual(transport.chat_calls, 1)

    def test_other_500_surfaces_the_bridge_words_once(self):
        client = _client()
        transport = _ScriptedTransport([("error", 500, OTHER_500_BODY)])
        with self.assertRaises(OllamaError) as ctx:
            _run(client, transport)
        self.assertEqual(str(ctx.exception), "the disk is on fire")
        self.assertEqual(ctx.exception.raw,
                         f"HTTP 500: {OTHER_500_BODY}")
        self.assertEqual(transport.chat_calls, 1)

    def test_template_500_keeps_note26_words_no_retry(self):
        client = _client()
        transport = _ScriptedTransport(
            [("error", 500, TEMPLATE_500_BODY)])
        with self.assertRaises(OllamaError) as ctx:
            _run(client, transport)
        self.assertIn("chat template rejected", str(ctx.exception))
        self.assertEqual(ctx.exception.raw, f"HTTP 500: {TEMPLATE_500_BODY}")
        self.assertEqual(transport.chat_calls, 1)

    def test_chunk_then_start_error_no_retry(self):
        client = _client()
        transport = _ScriptedTransport([
            ("stream_error", ["partial"], 500, START_BODY),
        ])
        seen = []
        with mock.patch.object(urllib.request, "urlopen", transport):
            with self.assertRaises(OllamaError) as ctx:
                for event in client.chat_stream(MODEL, MSGS, {}, []):
                    seen.append(event)
        # The partial chunk reached the consumer before the
        # failure, and seen output is never replayed.
        self.assertEqual(_content(seen), "partial")
        self.assertEqual(str(ctx.exception), START_TIMEOUT_MESSAGE)
        self.assertEqual(transport.chat_calls, 1)

    def test_matcher_helpers_and_no_retry_surface(self):
        self.assertTrue(llama_start_timeout(START_BODY))
        self.assertFalse(llama_start_timeout(OTHER_500_BODY))
        self.assertFalse(llama_start_timeout(""))
        self.assertEqual(friendly_http_error(500, START_BODY),
                         START_TIMEOUT_MESSAGE)
        self.assertIsNone(friendly_http_error(404, START_BODY))
        # The retry machinery is gone from the client: no delay,
        # no hook — the worker's hasattr wiring finds nothing.
        fresh = OllamaClient("http://127.0.0.1:11434")
        self.assertFalse(hasattr(fresh, "on_start_retry"))
        self.assertFalse(hasattr(fresh, "start_retry_delay"))
        # The log line constant survives for the facade scrub
        # path and the session log's vocabulary.
        self.assertTrue(START_RETRY_LOG_LINE)


class StartFixFacadeTests(unittest.TestCase):

    def test_facade_hook_property_still_forwards(self):
        # providers.py is untouched by the embed: its property
        # still forwards to the local client. Nothing calls the
        # hook any more (the local client never retries), so a
        # forwarded hook is inert — pinned so the property's
        # survival is a decision, not an accident.
        facade = ProviderClient(config={})
        hook = lambda line: None
        facade.on_start_retry = hook
        self.assertIs(facade.local.on_start_retry, hook)
        self.assertIs(facade.on_start_retry, hook)

    def test_facade_local_generation_no_retry(self):
        facade = ProviderClient(config={})
        transport = _ScriptedTransport([
            ("error", 500, START_BODY),
            ("stream", ["through the facade"]),
        ])
        with mock.patch.object(urllib.request, "urlopen", transport):
            with self.assertRaises(OllamaError) as ctx:
                list(facade.chat_stream(MODEL, MSGS, {}, []))
        self.assertEqual(str(ctx.exception), START_TIMEOUT_MESSAGE)
        self.assertEqual(transport.chat_calls, 1)

    def test_scrub_maps_start_timeout_and_429_still_maps(self):
        facade = ProviderClient(config={})
        scrubbed = facade._scrub_provider_error(
            "groq", f"Ollama returned HTTP 500: {START_BODY}")
        self.assertEqual(scrubbed, START_TIMEOUT_MESSAGE)
        rate = facade._scrub_provider_error(
            "groq", "Groq returned HTTP 429: rate limit reached, "
                    "tokens per minute (TPM)")
        self.assertTrue(rate.startswith("Groq rate limit reached"))


class _FakeEventLog:
    def __init__(self):
        self.records = []

    def record(self, kind, **fields):
        self.records.append((kind, fields))


class StartFixWorkerTests(unittest.TestCase):

    def _worker(self, client, log):
        from forge.worker import AgentWorker
        return AgentWorker(client, MODEL, [dict(m) for m in MSGS], {},
                           tempfile.mkdtemp(), eventlog=log)

    def test_worker_files_raw_and_plain_message_no_retry_line(self):
        log = _FakeEventLog()
        client = _client()
        worker = self._worker(client, log)
        # Construction wired nothing: the client has no hook
        # attribute for the worker's hasattr check to find.
        self.assertFalse(hasattr(client, "on_start_retry"))
        failures = []
        worker.failed.connect(failures.append)
        transport = _ScriptedTransport([("error", 500, START_BODY)] * 8)
        with mock.patch.object(urllib.request, "urlopen", transport):
            worker.run()
        # The owner-facing failure is the plain line; the raw
        # body is filed in the session log (the RATELIMITFIX
        # pattern) — and no start-retry line exists any more.
        self.assertEqual(failures, [START_TIMEOUT_MESSAGE])
        raw_records = [f for kind, f in log.records
                       if kind == "ollama_raw_error"]
        self.assertGreaterEqual(len(raw_records), 1)
        self.assertIn("timed out waiting for llama-server",
                      raw_records[0]["detail"])
        retries = [f for kind, f in log.records
                   if kind == "model_start_retry"]
        self.assertEqual(retries, [])
        self.assertGreaterEqual(transport.chat_calls, 1)


if __name__ == "__main__":
    unittest.main()
