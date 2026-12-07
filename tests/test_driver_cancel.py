"""The synth driver must tell the engine about cancellation without waiting for it."""
import builtins
import importlib.util
import logging
from pathlib import Path
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "addon"


class _Notifier:
    def __init__(self):
        self.calls = []

    def notify(self, **kwargs):
        self.calls.append(kwargs)


class _Player:
    def __init__(self, **kwargs):
        self.fed = []

    def feed(self, data, size=None, onDone=None):
        self.fed.append(bytes(data))
        if onDone is not None:
            onDone()

    def sync(self): pass
    def idle(self): pass
    def stop(self): pass
    def close(self): pass


def load_driver():
    """Import the driver package with NVDA replaced at its module boundary."""
    class _Command:
        pass

    class _BaseDriver:
        @staticmethod
        def VoiceSetting(): return "voice"
        @staticmethod
        def RateSetting(): return "rate"
        @staticmethod
        def VolumeSetting(): return "volume"
        def __init__(self): pass
        def terminate(self): pass

    commands = types.ModuleType("speech.commands")
    for name in ("BreakCommand", "IndexCommand", "LangChangeCommand", "RateCommand", "VolumeCommand"):
        setattr(commands, name, type(name, (_Command,), {}))
    speech = types.ModuleType("speech")
    speech.commands = commands
    handler = types.SimpleNamespace(
        SynthDriver=_BaseDriver,
        VoiceInfo=lambda *args: args,
        synthDoneSpeaking=_Notifier(),
        synthIndexReached=_Notifier(),
    )
    boundary = {
        "addonHandler": types.SimpleNamespace(initTranslation=lambda: None),
        "config": types.SimpleNamespace(conf={}),
        "nvwave": types.SimpleNamespace(WavePlayer=_Player),
        "synthDriverHandler": handler,
        "logHandler": types.SimpleNamespace(log=logging.getLogger("test")),
        "speech": speech,
        "speech.commands": commands,
    }
    patcher = patch.dict(sys.modules, boundary)
    patcher.start()
    spec = importlib.util.spec_from_file_location(
        "maxlogic_xtts_v2_under_test", ROOT / "synthDrivers/maxlogic_xtts_v2/__init__.py",
        submodule_search_locations=[str(ROOT / "synthDrivers/maxlogic_xtts_v2")],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, handler, patcher


class _SlowEngine:
    """Synthesis that only ends when cancelled, like a long utterance on a slow machine."""
    sample_rate = 24000
    voice_records = {}

    def __init__(self):
        self.cancelled = []
        self.synthesizing = threading.Event()
        self._stop = threading.Event()
        self._active_generation = None
        self.voice_requested = threading.Event()
        self.voice_release = threading.Event()

    def list_voices(self): return ["test"]
    def reload_voices(self, preferred_voice=None): return "test"
    def get_status(self): return {"providers": []}
    def close(self): pass

    def set_voice(self, voice):
        # The helper warms the voice up, and waits for any running synthesis first.
        self.voice_requested.set()
        self.voice_release.wait(10)

    def cancel(self, generation):
        self.cancelled.append(generation)
        if self._active_generation is not None and generation >= self._active_generation:
            self._stop.set()
        return True

    def stream_synthesize_to_int16(self, text, **kwargs):
        self._active_generation = kwargs["generation"]
        self.synthesizing.set()
        self._stop.wait(10)
        # A real engine hands back whatever it had generated when it was cancelled.
        yield b"\x01\x00" * 2400


class DriverCancelTests(unittest.TestCase):
    def setUp(self):
        self.module, self.handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        self.engine = _SlowEngine()
        with patch.object(self.module.SynthDriver, "_create_engine", lambda driver: self.engine):
            self.driver = self.module.SynthDriver()
        self.addCleanup(self.driver.terminate)

    def test_cancel_reaches_the_engine_while_it_is_synthesizing(self):
        self.driver.speak(["A long utterance that the user interrupts."])
        self.assertTrue(self.engine.synthesizing.wait(5))
        generation = self.driver._generation
        started = time.perf_counter()
        self.driver.cancel()
        self.assertLess(time.perf_counter() - started, 0.5, "cancel() waited for synthesis")
        self.assertIn(generation, self.engine.cancelled)
        self.assertEqual(self.handler.synthDoneSpeaking.calls, [])

    def test_audio_that_arrives_after_cancel_is_never_played(self):
        for attempt in range(5):
            self.engine.synthesizing.clear()
            self.engine._stop.clear()
            self.engine._active_generation = None
            self.driver.speak(["Text number %d that the user interrupts." % attempt])
            self.assertTrue(self.engine.synthesizing.wait(5))
            time.sleep(0.02)
            self.driver.cancel()
            time.sleep(0.15)
        self.assertEqual(self.driver._player.fed if self.driver._player else [], [])

    def test_changing_the_voice_does_not_wait_for_the_engine(self):
        self.addCleanup(self.engine.voice_release.set)
        self.driver._availableVoices = {"test": None, "other": None}
        started = time.perf_counter()
        self.driver._set_voice("other")
        self.assertLess(time.perf_counter() - started, 0.5, "the settings ring froze until the helper answered")
        self.assertEqual(self.driver._get_voice(), "other")
        self.assertTrue(self.engine.voice_requested.wait(5), "the engine was never told to warm the voice up")
        with self.assertRaises(KeyError):
            self.driver._set_voice("missing")



class _LoadingHelper(_SlowEngine):
    """A helper client whose model is still loading: every request waits."""

    def __init__(self):
        super().__init__()
        self.loaded = threading.Event()
        self.waited = []

    is_ready = property(lambda self: self.loaded.is_set())

    def list_voices(self):
        return []  # The helper reports its voices once it is ready.

    def reload_voices(self, preferred_voice=None):
        self.waited.append("reload_voices")
        self.loaded.wait(10)
        return "test"

    def call_when_ready(self, callback):
        self.on_ready = callback
        return True


class SynthSelectionTests(unittest.TestCase):
    def test_a_helper_that_cannot_start_is_announced_and_replaced(self):
        module, handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        switched, spoken, played = [], [], []

        class FailingHelper(_LoadingHelper):
            def call_if_start_fails(self, callback):
                self.on_failure = callback

        engine = FailingHelper()
        self.addCleanup(engine.loaded.set)
        boundary = patch.dict(sys.modules, {
            "core": types.SimpleNamespace(callLater=lambda delay, callback, *args: callback(*args)),
            "ui": types.SimpleNamespace(message=spoken.append),
        })
        with boundary, patch.object(builtins, "_", lambda text: text, create=True), \
                patch.object(module, "play_loading_sound", lambda kind, wait=False, logger=None: played.append(kind)), \
                patch.object(module.SynthDriver, "_create_engine", lambda driver: engine):
            driver = module.SynthDriver()
            self.addCleanup(driver.terminate)
            handler.getSynth = lambda: driver
            handler.findAndSetNextSynth = switched.append
            engine.on_failure("no Python")
        self.assertEqual(switched, ["maxlogic_xtts_v2"])
        self.assertIn("could not start", spoken[0])
        self.assertNotIn("ready", played)

    def test_selecting_the_synth_does_not_wait_for_the_model(self):
        module, handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        engine = _LoadingHelper()
        self.addCleanup(engine.loaded.set)
        started = time.perf_counter()
        with patch.object(module.SynthDriver, "_create_engine", lambda driver: engine):
            driver = module.SynthDriver()
        self.addCleanup(driver.terminate)
        self.assertLess(time.perf_counter() - started, 0.5, "NVDA waited for the model to load")
        self.assertEqual(engine.waited, [])
        # The voice list comes from the voice store, as the helper builds it.
        from maxlogic_xtts_v2_under_test._voice_store import discover_voice_records
        records, __ = discover_voice_records(str(ROOT / "synthDrivers/maxlogic_xtts_v2"), [("package", str(ROOT / "synthDrivers/maxlogic_xtts_v2"))])
        self.assertEqual(sorted(driver.availableVoices), sorted(records))

    def test_sounds_announce_the_model_loading_and_ready(self):
        module, handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        played = []
        engine = _LoadingHelper()
        self.addCleanup(engine.loaded.set)
        with patch.object(module, "play_loading_sound", lambda kind, wait=False, logger=None: played.append((kind, wait))),                 patch.object(module.SynthDriver, "_create_engine", lambda driver: engine):
            driver = module.SynthDriver()
            self.addCleanup(driver.terminate)
            self.assertEqual(played, [("loading", False)])
            engine.loaded.set()
            engine.on_ready()
        # Speech waits for the ready sound, so the two never overlap.
        self.assertEqual(played, [("loading", False), ("ready", True)])

    def test_a_waiting_sound_repeats_until_ready_and_stops_when_the_synth_is_switched_away(self):
        import functools
        module, handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        played = []
        engine = _LoadingHelper()
        self.addCleanup(engine.loaded.set)
        fast = functools.partial(module.LoadingAnnouncer, interval=0.05)
        with patch.object(module, "play_loading_sound", lambda kind, wait=False, logger=None: played.append(kind)),                 patch.object(module, "LoadingAnnouncer", fast),                 patch.object(module.SynthDriver, "_create_engine", lambda driver: engine):
            driver = module.SynthDriver()
            time.sleep(0.3)
            self.assertGreaterEqual(played.count("waiting"), 3, "no repeated waiting sound while loading")
            driver.terminate()
            heard = len(played)
            time.sleep(0.2)
        self.assertEqual(len(played), heard, "waiting sounds went on after the synth was switched away")
        self.assertNotIn("ready", played)

    def test_no_sound_when_the_engine_is_ready_at_once(self):
        module, handler, patcher = load_driver()
        self.addCleanup(patcher.stop)
        self.addCleanup(sys.modules.pop, "maxlogic_xtts_v2_under_test", None)
        played = []
        engine = _SlowEngine()
        with patch.object(module, "play_loading_sound", lambda kind, wait=False, logger=None: played.append(kind)),                 patch.object(module.SynthDriver, "_create_engine", lambda driver: engine):
            driver = module.SynthDriver()
            self.addCleanup(driver.terminate)
        self.assertEqual(played, [])


if __name__ == "__main__":
    unittest.main()
