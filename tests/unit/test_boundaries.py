"""Enforce that autocontrol/core stays free of native, UI, device, network, and model imports."""

import ast
import pathlib
import unittest

CORE_DIR = pathlib.Path(__file__).resolve().parents[2] / "autocontrol" / "core"

FORBIDDEN_ROOTS = frozenset({
    "asyncio",
    "comtypes",
    "cryptography",
    "ctypes",
    "cv2",
    "http",
    "httpx",
    "msgspec",
    "numpy",
    "pynvml",
    "PySide6",
    "send2trash",
    "sherpa_onnx",
    "socket",
    "sounddevice",
    "subprocess",
    "urllib",
    "windows_capture",
    "winrt",
})

FORBIDDEN_PREFIXES = (
    "autocontrol.platform_win32",
    "autocontrol.supervisor",
)


def _is_forbidden(module_name: str) -> bool:
    root = module_name.split(".", 1)[0]
    if root in FORBIDDEN_ROOTS:
        return True
    return any(
        module_name == prefix or module_name.startswith(f"{prefix}.")
        for prefix in FORBIDDEN_PREFIXES
    )


class CoreBoundaryTests(unittest.TestCase):
    def test_core_has_no_forbidden_imports(self) -> None:
        files = sorted(CORE_DIR.rglob("*.py"))
        self.assertTrue(files, f"No Python files found under {CORE_DIR}")
        violations: list[str] = []
        for path in files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if _is_forbidden(alias.name):
                            violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
                elif (
                    isinstance(node, ast.ImportFrom)
                    and node.module
                    and _is_forbidden(node.module)
                ):
                    violations.append(f"{path.name}:{node.lineno}: from {node.module} import ...")
        self.assertEqual(violations, [], f"Forbidden imports in autocontrol/core: {violations}")
