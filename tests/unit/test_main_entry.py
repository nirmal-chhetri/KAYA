"""Unit tests for kaya/__main__.py DPI-v2-first initialization and Guide CLI."""

from __future__ import annotations

import ast
import pathlib
import tempfile
import unittest

from kaya.__main__ import main

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MAIN_FILE = REPO_ROOT / "kaya" / "__main__.py"


class MainEntryTests(unittest.TestCase):
    def test_main_module_has_no_top_level_gui_imports_before_dpi_init(self) -> None:
        tree = ast.parse(MAIN_FILE.read_text(encoding="utf-8"), filename=str(MAIN_FILE))
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotEqual(alias.name.split(".")[0], "PySide6")
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotEqual(node.module.split(".")[0], "PySide6")

    def test_version_and_manifest_check_cli(self) -> None:
        self.assertEqual(main(["--version"]), 0)
        with tempfile.TemporaryDirectory() as tmp:
            # Missing artifacts under empty tempdir must fail closed (non-zero)
            rc = main(["--check-manifest", "--artifact-root", tmp])
            self.assertNotEqual(rc, 0)
