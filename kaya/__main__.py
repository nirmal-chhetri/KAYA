"""KAYA CLI / read-only Guide entrypoint with Line-1 Per-Monitor DPI v2 initialization.

Establishes DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 before any GUI, Qt, or
perception toolkit import (docs/11 §3.1 & §5.1). Slice 2 restricts runtime execution
strictly to ExecutionMode.GUIDE (zero OS actuation).
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from collections.abc import Sequence

from kaya.config import (
    DEFAULT_BINARY_MANIFEST_PATH,
    load_binary_manifest,
    verify_manifest_files,
)
from kaya.platform_win32 import enable_per_monitor_dpi_v2, sample_power_status

KAYA_VERSION: str = "0.1.0-slice2-guide"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kaya",
        description="KAYA local computer-use assistant (Slice 2 Read-Only Windows Guide)",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print KAYA version and exit.",
    )
    parser.add_argument(
        "--check-manifest",
        action="store_true",
        help="Verify pinned binary_manifest.json SHA-256/sizes and bin/cpu CUDA isolation.",
    )
    parser.add_argument(
        "--manifest",
        type=pathlib.Path,
        default=DEFAULT_BINARY_MANIFEST_PATH,
        help="Path to binary_manifest.json.",
    )
    parser.add_argument(
        "--artifact-root",
        type=pathlib.Path,
        default=None,
        help="Override artifact root directory for --check-manifest.",
    )
    parser.add_argument(
        "--guide-fixture",
        action="store_true",
        help="Launch the consenting read-only Guide Settings Toggle fixture (Windows + PySide6).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """KAYA main entrypoint (DPI-v2 initialized before any GUI import)."""
    # Line 1 runtime invariant: establish Per-Monitor DPI v2 before any GUI/Qt import.
    dpi_result = enable_per_monitor_dpi_v2()

    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.version:
        print(f"KAYA {KAYA_VERSION} (dpi_v2={dpi_result.per_monitor_v2})")
        return 0

    if args.check_manifest:
        try:
            manifest = load_binary_manifest(args.manifest)
            report = verify_manifest_files(manifest, root_dir=args.artifact_root)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"manifest verification error: {exc}\n")
            return 2
        summary = {
            "ok": report.ok,
            "checked": len(report.results),
            "failed": [r.path for r in report.results if not r.ok],
            "cpu_cuda_dlls_found": list(report.cpu_cuda_dlls_found),
            "power_source": sample_power_status().value,
            "dpi_v2_ok": dpi_result.ok,
        }
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0 if report.ok else 1

    if args.guide_fixture:
        if sys.platform != "win32":
            sys.stderr.write("--guide-fixture requires Windows\n")
            return 1
        from PySide6.QtWidgets import QApplication, QWidget

        from kaya.ui.guide_fixture import (
            ConsentingFixtureModel,
            create_consenting_fixture_window,
        )

        app = QApplication.instance() or QApplication([])
        model = ConsentingFixtureModel()
        window = create_consenting_fixture_window(model)
        assert isinstance(window, QWidget)
        window.show()
        return int(app.exec())

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
