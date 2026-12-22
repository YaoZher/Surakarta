"""Test the optional build without requiring a compiler for Python-only users."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import build_native


class NativeBuildTests(unittest.TestCase):
    def test_only_successful_build_replaces_existing_library(self):
        with tempfile.TemporaryDirectory(prefix="棋盘 build ") as folder:
            root = Path(folder).resolve()
            (root / "engine").mkdir()
            library = root / "engine" / build_native.LIBRARY
            library.write_bytes(b"previous")

            def compile_source(source, work):
                self.assertEqual(source, root / "native" / "engine.cpp")
                self.assertEqual(work.parent, root / "build")
                (work / build_native.LIBRARY).write_bytes(b"partial")
                raise subprocess.CalledProcessError(1, "compiler")

            with patch.object(build_native, "_compile", side_effect=compile_source):
                with self.assertRaises(subprocess.CalledProcessError):
                    build_native.build(root)
            self.assertEqual(library.read_bytes(), b"previous")
            self.assertFalse(list((root / "build").iterdir()))

            def compile_successfully(source, work):
                (work / build_native.LIBRARY).write_bytes(b"complete")

            with patch.object(build_native, "_compile", side_effect=compile_successfully):
                self.assertEqual(build_native.build(root), library)
            self.assertEqual(library.read_bytes(), b"complete")
            self.assertFalse(list((root / "build").iterdir()))
