import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import legacy_v5_sources as legacy


class LegacySourceTest(unittest.TestCase):
    def test_exact_sources_load_without_network(self):
        with patch("urllib.request.urlopen", side_effect=AssertionError("Network unavailable")):
            for name in legacy.SOURCE_BLOBS:
                with self.subTest(name=name):
                    source = legacy.read_legacy(name)
                    compile(source, name, "exec")

    def test_sources_resolve_from_private_producer_working_directory(self):
        before = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            try:
                os.chdir(temporary)
                self.assertIn(b"import", legacy.read_legacy("patch_app_ready_producer.py"))
            finally:
                os.chdir(before)

    def test_tampered_source_is_rejected(self):
        name = "build_app_ready_from_device.py"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / name).write_bytes(legacy.read_legacy(name) + b"\n# changed\n")
            with patch.object(legacy, "LEGACY_ROOT", root):
                with self.assertRaisesRegex(RuntimeError, "integrity mismatch"):
                    legacy.read_legacy(name)

    def test_unlisted_paths_are_rejected(self):
        with self.assertRaises(ValueError):
            legacy.read_legacy("../../other.py")
