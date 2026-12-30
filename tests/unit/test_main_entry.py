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

    def test_guide_cli_args_and_fail_closed_on_missing_manifest(self) -> None:
        from kaya.__main__ import _build_parser

        args = _build_parser().parse_args(
            [
                "--guide",
                "--profile",
                "cuda",
                "--goal",
                "Highlight Dark Mode",
                "--target-title",
                "KAYA Consenting Settings Fixture",
                "--need-image",
            ]
        )
        self.assertTrue(args.guide)
        self.assertEqual(args.profile, "cuda")
        self.assertEqual(args.goal, "Highlight Dark Mode")
        self.assertEqual(args.target_title, "KAYA Consenting Settings Fixture")
        self.assertTrue(args.need_image)

        with tempfile.TemporaryDirectory() as tmp:
            # --guide MUST fail closed when manifest artifacts are missing
            rc = main(
                [
                    "--guide",
                    "--artifact-root",
                    tmp,
                    "--goal",
                    "Highlight Dark Mode",
                ]
            )
            self.assertNotEqual(rc, 0)

    def test_resolve_guide_profile_uses_admission_and_falls_back_cleanly(self) -> None:
        from kaya.__main__ import resolve_guide_profile
        from kaya.brain.server_manager import LaunchSpec, ModelProfileKind
        from kaya.config import KayaSettings, load_binary_manifest
        from kaya.core.admission import Sample
        from kaya.platform_win32 import PowerSource

        class _NoopLauncher:
            def start(self, spec: LaunchSpec) -> int:
                _ = spec
                return 1

            def stop(self, *, timeout_ms: int = 2000) -> bool:
                _ = timeout_ms
                return True

            def is_running(self) -> bool:
                return False

        manifest = load_binary_manifest()
        settings = KayaSettings.from_manifest(manifest)
        launcher = _NoopLauncher()

        # 1) AC with ample RAM + Commit + GPU -> admits AC_4B_CUDA
        rich = Sample(
            captured_ms=1000,
            available_ram=8_000_000_000,
            commit_limit=24_000_000_000,
            committed=8_000_000_000,
            gpu_budget=5_500_000_000,
            gpu_used=500_000_000,
            gpu_owner="llama-server",
        )
        self.assertIs(
            resolve_guide_profile(
                requested="auto",
                power=PowerSource.AC,
                sample=rich,
                now_ms=1100,
                settings=settings,
                manifest=manifest,
                launcher=launcher,
            ),
            ModelProfileKind.AC_4B_CUDA,
        )

        # 2) AC with tight VRAM (or missing GPU telemetry) -> falls back to BATTERY_0_8B_CPU
        tight_gpu = Sample(
            captured_ms=1000,
            available_ram=4_000_000_000,
            commit_limit=24_000_000_000,
            committed=8_000_000_000,
            gpu_budget=3_000_000_000,
            gpu_used=1_000_000_000,
            gpu_owner="llama-server",
        )
        self.assertIs(
            resolve_guide_profile(
                requested="auto",
                power=PowerSource.AC,
                sample=tight_gpu,
                now_ms=1100,
                settings=settings,
                manifest=manifest,
                launcher=launcher,
            ),
            ModelProfileKind.BATTERY_0_8B_CPU,
        )

        # 3) AC with severely exhausted RAM -> UNAVAILABLE (fail closed)
        exhausted = Sample(
            captured_ms=1000,
            available_ram=256_000_000,
            commit_limit=8_000_000_000,
            committed=7_800_000_000,
        )
        self.assertIs(
            resolve_guide_profile(
                requested="auto",
                power=PowerSource.AC,
                sample=exhausted,
                now_ms=1100,
                settings=settings,
                manifest=manifest,
                launcher=launcher,
            ),
            ModelProfileKind.UNAVAILABLE,
        )

        # 4) BATTERY / UNKNOWN power never admits AC_4B_CUDA even with rich sample
        for pwr in (PowerSource.BATTERY, PowerSource.UNKNOWN):
            self.assertIs(
                resolve_guide_profile(
                    requested="auto",
                    power=pwr,
                    sample=rich,
                    now_ms=1100,
                    settings=settings,
                    manifest=manifest,
                    launcher=launcher,
                ),
                ModelProfileKind.BATTERY_0_8B_CPU,
            )
