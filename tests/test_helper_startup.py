"""Starting, failing to start and closing the speech helper, with a stand-in helper process."""
import json
import logging
from pathlib import Path
import sys
import threading
import time
import unittest


SYNTH_ROOT = Path(__file__).resolve().parents[1] / "addon/synthDrivers/maxlogic_xtts_v2"
READY = "import json,sys,time\nprint(json.dumps({'ok': True, 'type': 'ready'}), flush=True)\n"
BUSY = READY + "time.sleep(60)\n"
LOADING = "import time\ntime.sleep(60)\n"


class HelperStartupTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(SYNTH_ROOT))
        self.addCleanup(sys.path.remove, str(SYNTH_ROOT))
        from _helper_client import HelperEngineClient
        self.base = HelperEngineClient
        logger = logging.getLogger("xtts-helper-startup-test")
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        self.logger = logger

    def client(self, script, **kwargs):
        command = [sys.executable, "-c", script]
        cls = type("Client", (self.base,), {"_candidate_commands": classmethod(lambda cls, root: [command])})
        client = cls(str(SYNTH_ROOT), self.logger, **kwargs)
        self.addCleanup(client.close, timeout=0)
        return client

    def in_thread(self, work):
        errors = []

        def run():
            try:
                work()
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread, errors

    def wait_for(self, condition):
        deadline = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), deadline, "the helper never got there")
            time.sleep(0.01)

    def test_a_background_start_does_not_launch_a_second_helper(self):
        client = self.client(BUSY, defer_start=True)
        # A request that wins the race has started the helper before the start thread gets its turn.
        client.wait_ready()
        process = client._process
        self.addCleanup(process.kill)
        client._start_in_background(False)
        self.assertIs(client._process, process, "a second helper replaced the first, which stays in memory")

    def test_a_failed_background_start_is_reported(self):
        client = self.client("raise SystemExit(1)", wait_until_ready=False)
        reported = threading.Event()
        errors = []
        client.call_if_start_fails(lambda error: (errors.append(error), reported.set()))
        self.assertTrue(reported.wait(20), "nobody heard that the helper could not start")
        self.assertIn("Unable to start", errors[0])
        late = []
        client.call_if_start_fails(late.append)
        self.assertEqual(late, errors)

    def test_closing_ends_a_helper_that_is_still_loading(self):
        client = self.client(LOADING, defer_start=True)
        thread, errors = self.in_thread(client.wait_ready)
        self.wait_for(lambda: client._process is not None)
        client.close()
        thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertTrue(errors)

    def test_closing_with_a_timeout_ends_a_busy_helper(self):
        client = self.client(BUSY)
        thread, errors = self.in_thread(client.get_cache_stats)
        self.wait_for(lambda: client._request_active)
        started = time.monotonic()
        client.close(timeout=0.2)
        thread.join(20)
        self.assertLess(time.monotonic() - started, 20, "closing waited for the request")
        self.assertFalse(thread.is_alive())

    def test_replies_left_from_an_abandoned_stream_are_skipped(self):
        stale = json.dumps({"ok": True, "id": 999, "type": "audio_chunk"})
        reply = json.dumps({"ok": True, "id": 1, "voices": ["a"], "current_voice": "a"})
        script = READY + "sys.stdin.readline()\nprint(%r)\nprint(%r, flush=True)\nsys.stdin.readline()\n" % (stale, reply)
        client = self.client(script)
        self.assertEqual(client.reload_voices(), "a")


if __name__ == "__main__":
    unittest.main()
