"""One damaged voice must not take the others with it."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch


SYNTH_ROOT = Path(__file__).resolve().parents[1] / "addon/synthDrivers/maxlogic_xtts_v2"


class VoiceStoreRecoveryTests(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory(prefix="xtts-voice-store-")
        self.addCleanup(data.cleanup)
        environment = patch.dict(os.environ, APPDATA=data.name)
        environment.start()
        self.addCleanup(environment.stop)
        sys.path.insert(0, str(SYNTH_ROOT))
        self.addCleanup(sys.path.remove, str(SYNTH_ROOT))
        import _voice_store
        from _paths import get_temp_dir
        self.store = _voice_store
        self.temp_dir = Path(get_temp_dir(create=True))
        self.data = Path(data.name)

    def profile(self, name, metadata=None):
        folder = Path(self.store.get_user_voice_profile_dir(name))
        folder.mkdir(parents=True)
        (folder / "reference.wav").write_bytes(b"audio")
        if metadata is not None:
            (folder / "profile.json").write_text(metadata, encoding="utf-8")

    def test_damaged_profiles_are_skipped(self):
        self.profile("good")
        self.profile("truncated", "{\"voiceId\": ")
        self.profile("list", "[]")
        records, __ = self.store.discover_voice_records(None, [])
        self.assertEqual(list(records), ["good"])

    def test_a_rejected_archive_leaves_no_temporary_folder(self):
        broken = self.data / "broken.zip"
        broken.write_bytes(b"not a zip")
        empty = self.data / "empty.zip"
        with zipfile.ZipFile(empty, "w") as archive:
            archive.writestr("notes.txt", "no voice here")
        for source in (broken, empty):
            with self.subTest(source=source.name):
                with self.assertRaises(self.store.VoiceStoreError):
                    self.store.install_voice_files(str(source), source_type="local-file")
                with self.assertRaises(self.store.VoiceStoreError):
                    self.store.resolve_preview_reference_paths(str(source))
                self.assertEqual(os.listdir(self.temp_dir), [])


if __name__ == "__main__":
    unittest.main()
