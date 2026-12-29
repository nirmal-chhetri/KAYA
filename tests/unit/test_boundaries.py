"""Enforce that kaya/core, kaya/safety, kaya/brain, kaya/memory, and kaya/config.py stay free of native, UI, device, network, and model imports."""

import ast
import pathlib
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CORE_DIR = REPO_ROOT / "kaya" / "core"
SAFETY_DIR = REPO_ROOT / "kaya" / "safety"
BRAIN_DIR = REPO_ROOT / "kaya" / "brain"
MEMORY_DIR = REPO_ROOT / "kaya" / "memory"
CONFIG_FILE = REPO_ROOT / "kaya" / "config.py"

FORBIDDEN_ROOTS = frozenset({
    "asyncio",
    "comtypes",
    "cryptography",
    "ctypes",
    "cv2",
    "http",
    "httpx",
    "importlib",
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

PLATFORM_PREFIXES = (
    "kaya.platform_win32",
    "kaya.supervisor",
    "kaya.watchdog",
)

CORE_FORBIDDEN_PREFIXES = (
    *PLATFORM_PREFIXES,
    "kaya.safety",
)


def _is_forbidden(module_name: str, prefixes: tuple[str, ...]) -> bool:
    root = module_name.split(".", 1)[0]
    if root in FORBIDDEN_ROOTS:
        return True
    return any(
        module_name == prefix or module_name.startswith(f"{prefix}.")
        for prefix in prefixes
    )


def _scan_file(path: pathlib.Path, prefixes: tuple[str, ...]) -> list[str]:
    if not path.is_file():
        return [f"Python file not found: {path}"]
    violations: list[str] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden(alias.name, prefixes):
                    violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and _is_forbidden(node.module, prefixes)
        ):
            violations.append(f"{path.name}:{node.lineno}: from {node.module} import ...")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "__import__"
        ):
            violations.append(f"{path.name}:{node.lineno}: dynamic __import__(...) call")
    return violations


def _scan_dir(directory: pathlib.Path, prefixes: tuple[str, ...]) -> list[str]:
    files = sorted(directory.rglob("*.py"))
    if not files:
        return [f"No Python files found under {directory}"]
    violations: list[str] = []
    for path in files:
        violations.extend(_scan_file(path, prefixes))
    return violations


class CoreBoundaryTests(unittest.TestCase):
    def test_core_has_no_forbidden_imports(self) -> None:
        violations = _scan_dir(CORE_DIR, CORE_FORBIDDEN_PREFIXES)
        self.assertEqual(violations, [], f"Forbidden imports in kaya/core: {violations}")

    def test_safety_has_no_forbidden_imports(self) -> None:
        violations = _scan_dir(SAFETY_DIR, PLATFORM_PREFIXES)
        self.assertEqual(violations, [], f"Forbidden imports in kaya/safety: {violations}")

    def test_brain_has_no_forbidden_imports(self) -> None:
        violations = _scan_dir(BRAIN_DIR, PLATFORM_PREFIXES)
        self.assertEqual(violations, [], f"Forbidden imports in kaya/brain: {violations}")

    def test_memory_has_no_forbidden_imports(self) -> None:
        violations = _scan_dir(MEMORY_DIR, PLATFORM_PREFIXES)
        self.assertEqual(violations, [], f"Forbidden imports in kaya/memory: {violations}")

    def test_config_has_no_forbidden_imports(self) -> None:
        violations = _scan_file(CONFIG_FILE, PLATFORM_PREFIXES)
        self.assertEqual(violations, [], f"Forbidden imports in kaya/config.py: {violations}")
