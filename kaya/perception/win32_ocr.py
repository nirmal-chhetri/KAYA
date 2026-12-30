"""Hardened 1080p WinRT OCR pipeline and UIA IoU deduplicator (AC-06, AC-14).

Implements docs/11 Subsystem 3.3 #4-5:
- Capability readiness probe verifying package identity / runtime availability,
  installed language packs, and max_image_dimension; unavailable detectors fail closed.
- Remaining-budget caller deadline enforcement (220-250 ms) discarding late callbacks.
- Protection-before-pruning scanning ALL raw OCR words (including beyond MAX_OCR_NODES=100)
  for auth/password/OTP indicators before IoU deduplication or capping.
- Exact physical-box IoU deduplication against UIA nodes and canonical @1..@100 ref assignment.
- Concrete WinRtOcrBackend closes SoftwareBitmap in a finally block on all paths.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kaya.core.schemas import MAX_OCR_NODES, AffordanceNode, RectPhys
from kaya.safety.sanitizer import sanitize_untrusted_text

DEFAULT_OCR_DEADLINE_MS: int = 220
MAX_OCR_DEADLINE_MS: int = 250
DEFAULT_UIA_IOU_THRESHOLD: float = 0.5

_AUTH_OCR_RE = re.compile(
    r"\b(?:password|passcode|passkey|one[\s-]?time[\s-]?(?:code|password|pin)|"
    r"2fa|mfa|otp|two[\s-]?factor|verification[\s-]?code|security[\s-]?code|"
    r"authenticator|cvv|cvc|pin[\s-]?code|seed[\s-]?phrase|recovery[\s-]?key)\b",
    re.IGNORECASE,
)


def _require_int(value: object, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an int (got {type(value).__name__})")
    return value


def _require_bool(value: object, name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{name} must be a bool (got {type(value).__name__})")
    return value


class OcrAvailability(StrEnum):
    READY = "ready"
    NO_PACKAGE_IDENTITY = "no_package_identity"
    MISSING_LANGUAGE = "missing_language"
    UNSUPPORTED_DIMENSION = "unsupported_dimension"
    ACTIVATION_FAILED = "activation_failed"


@dataclass(frozen=True, slots=True)
class OcrCapabilityReport:
    """Capability readiness probe output for desktop WinRT OCR."""

    availability: OcrAvailability
    languages: tuple[str, ...]
    max_image_dimension: int
    detail: str = ""

    @property
    def is_ready(self) -> bool:
        return (
            self.availability is OcrAvailability.READY
            and bool(self.languages)
            and self.max_image_dimension > 0
        )


@dataclass(frozen=True, slots=True)
class RawOcrWord:
    """One recognized OCR word box in physical virtual-desktop coordinates."""

    text: str
    rect_phys: RectPhys
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class OcrRunResult:
    """Screened, deduplicated OCR result bounded to MAX_OCR_NODES."""

    ok: bool
    available: bool
    timed_out: bool
    has_auth_or_password_screen: bool | None
    nodes: tuple[AffordanceNode, ...]
    raw_word_count: int
    deduped_count: int
    elapsed_ms: int
    reason_code: str


class OcrEngineBackend(Protocol):
    """Protocol abstracting WinRT OcrEngine for deterministic offline testing."""

    def probe_capabilities(self) -> OcrCapabilityReport: ...

    def recognize(
        self,
        bgra_bytes: bytes,
        *,
        width: int,
        height: int,
        origin_phys: tuple[int, int],
    ) -> tuple[RawOcrWord, ...]: ...


def compute_rect_iou(a: RectPhys, b: RectPhys) -> float:
    """Compute intersection-over-union in physical pixels for two RectPhys boxes."""
    if not isinstance(a, RectPhys) or not isinstance(b, RectPhys):
        raise TypeError("a and b must be RectPhys")
    inter_l = max(a.left, b.left)
    inter_t = max(a.top, b.top)
    inter_r = min(a.right, b.right)
    inter_b = min(a.bottom, b.bottom)
    inter_w = max(0, inter_r - inter_l)
    inter_h = max(0, inter_b - inter_t)
    inter_area = inter_w * inter_h
    if inter_area == 0:
        return 0.0
    area_a = a.width * a.height
    area_b = b.width * b.height
    union = area_a + area_b - inter_area
    if union <= 0:
        return 0.0
    return inter_area / union


def _ocr_words_contain_auth(words: Sequence[RawOcrWord]) -> bool:
    for word in words:
        comp = sanitize_untrusted_text(word.text).comparison
        if _AUTH_OCR_RE.search(comp) is not None:
            return True
    # Screen 2-word and 3-word windows (e.g. "Verification Code", "One Time Code") across ALL raw words.
    n = len(words)
    for win_len in (2, 3):
        for idx in range(n - win_len + 1):
            phrase = " ".join(words[idx + k].text for k in range(win_len))
            comp = sanitize_untrusted_text(phrase).comparison
            if _AUTH_OCR_RE.search(comp) is not None:
                return True
    return False


class OcrPipeline:
    """Deadline-bounded OCR pipeline enforcing protection-before-pruning and UIA IoU dedup."""

    def __init__(
        self,
        backend: OcrEngineBackend,
        *,
        iou_threshold: float = DEFAULT_UIA_IOU_THRESHOLD,
    ) -> None:
        if not (0.0 < iou_threshold <= 1.0):
            raise ValueError("iou_threshold must be in (0.0, 1.0]")
        self._backend = backend
        self._iou_threshold = iou_threshold
        self._lock = threading.Lock()
        self._busy: bool = False

    def probe(self) -> OcrCapabilityReport:
        try:
            return self._backend.probe_capabilities()
        except Exception as exc:  # noqa: BLE001
            return OcrCapabilityReport(
                availability=OcrAvailability.ACTIVATION_FAILED,
                languages=(),
                max_image_dimension=0,
                detail=str(exc),
            )

    def run_ocr(
        self,
        *,
        bgra_bytes: bytes,
        width: int,
        height: int,
        origin_phys: tuple[int, int],
        uia_nodes: Sequence[AffordanceNode],
        remaining_budget_ms: int = DEFAULT_OCR_DEADLINE_MS,
        scope_permitted: bool = True,
    ) -> OcrRunResult:
        """Run deadline-bounded OCR with protection screening prior to IoU dedup and 100-node cap."""
        _require_bool(scope_permitted, "scope_permitted")
        _require_int(width, "width")
        _require_int(height, "height")
        _require_int(remaining_budget_ms, "remaining_budget_ms")

        if not scope_permitted:
            return OcrRunResult(
                ok=False,
                available=True,
                timed_out=False,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=0,
                reason_code="scope_denied",
            )

        if width <= 0 or height <= 0 or len(bgra_bytes) < width * height * 4:
            return OcrRunResult(
                ok=False,
                available=True,
                timed_out=False,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=0,
                reason_code="invalid_frame_buffer",
            )

        cap = self.probe()
        if not cap.is_ready:
            return OcrRunResult(
                ok=False,
                available=False,
                timed_out=False,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=0,
                reason_code=cap.availability.value,
            )

        if width > cap.max_image_dimension or height > cap.max_image_dimension:
            return OcrRunResult(
                ok=False,
                available=False,
                timed_out=False,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=0,
                reason_code=OcrAvailability.UNSUPPORTED_DIMENSION.value,
            )

        effective_budget = min(remaining_budget_ms, MAX_OCR_DEADLINE_MS)
        if effective_budget <= 0:
            return OcrRunResult(
                ok=False,
                available=True,
                timed_out=True,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=0,
                reason_code="ocr_budget_exhausted",
            )

        with self._lock:
            if self._busy:
                return OcrRunResult(
                    ok=False,
                    available=True,
                    timed_out=True,
                    has_auth_or_password_screen=None,
                    nodes=(),
                    raw_word_count=0,
                    deduped_count=0,
                    elapsed_ms=0,
                    reason_code="ocr_worker_busy",
                )
            self._busy = True

        start = time.monotonic()
        done = threading.Event()
        holder: list[tuple[RawOcrWord, ...]] = []
        err_holder: list[BaseException] = []

        def _worker() -> None:
            try:
                res = self._backend.recognize(
                    bgra_bytes,
                    width=width,
                    height=height,
                    origin_phys=origin_phys,
                )
                holder.append(res)
            except BaseException as exc:  # noqa: BLE001
                err_holder.append(exc)
            finally:
                with self._lock:
                    self._busy = False
                done.set()

        t = threading.Thread(target=_worker, name="kaya-ocr-worker", daemon=True)
        t.start()
        finished = done.wait(timeout=effective_budget / 1000.0)
        elapsed_ms = max(0, int((time.monotonic() - start) * 1000))

        if not finished:
            return OcrRunResult(
                ok=False,
                available=True,
                timed_out=True,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=elapsed_ms,
                reason_code="ocr_deadline_exceeded",
            )

        if err_holder:
            return OcrRunResult(
                ok=False,
                available=False,
                timed_out=False,
                has_auth_or_password_screen=None,
                nodes=(),
                raw_word_count=0,
                deduped_count=0,
                elapsed_ms=elapsed_ms,
                reason_code="ocr_backend_error",
            )

        raw_words = holder[0]
        raw_count = len(raw_words)

        # Protection-before-pruning across ALL raw words (AC-06 / AC-14).
        if _ocr_words_contain_auth(raw_words):
            return OcrRunResult(
                ok=False,
                available=True,
                timed_out=False,
                has_auth_or_password_screen=True,
                nodes=(),
                raw_word_count=raw_count,
                deduped_count=0,
                elapsed_ms=elapsed_ms,
                reason_code="auth_or_password_detected",
            )

        uia_rects = [n.rect_phys for n in uia_nodes if n.source == "uia"]
        deduped = 0
        nodes: list[AffordanceNode] = []
        for word in raw_words:
            if word.rect_phys.width <= 0 or word.rect_phys.height <= 0:
                continue
            if any(
                compute_rect_iou(word.rect_phys, u_rect) >= self._iou_threshold
                for u_rect in uia_rects
            ):
                deduped += 1
                continue
            sanitized = sanitize_untrusted_text(word.text).display.strip()
            if not sanitized:
                continue
            if len(nodes) >= MAX_OCR_NODES:
                break
            ref = f"@{len(nodes) + 1}"
            nodes.append(
                AffordanceNode(
                    ref=ref,
                    source="ocr",
                    role="Text",
                    name=sanitized,
                    automation_id="",
                    help_text="",
                    rect_phys=word.rect_phys,
                    is_enabled=True,
                    is_password=False,
                    is_scrollable=False,
                    supports_invoke=False,
                    supports_set_value=False,
                )
            )

        return OcrRunResult(
            ok=True,
            available=True,
            timed_out=False,
            has_auth_or_password_screen=False,
            nodes=tuple(nodes),
            raw_word_count=raw_count,
            deduped_count=deduped,
            elapsed_ms=elapsed_ms,
            reason_code="ok",
        )


class WinRtOcrBackend:
    """Concrete Windows WinRT OcrEngine backend (lazy imports, guaranteed bitmap close)."""

    def __init__(self, *, language_tag: str = "en-US") -> None:
        self._language_tag = language_tag

    def probe_capabilities(self) -> OcrCapabilityReport:
        if sys.platform != "win32":
            return OcrCapabilityReport(
                availability=OcrAvailability.ACTIVATION_FAILED,
                languages=(),
                max_image_dimension=0,
                detail="non_windows",
            )
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine

            langs = tuple(
                str(lang.language_tag) for lang in OcrEngine.available_recognizer_languages
            )
            max_dim = int(OcrEngine.max_image_dimension)
            if not langs:
                return OcrCapabilityReport(
                    availability=OcrAvailability.MISSING_LANGUAGE,
                    languages=(),
                    max_image_dimension=max_dim,
                    detail="no_ocr_languages_installed",
                )
            lang_obj = Language(self._language_tag)
            if not OcrEngine.is_language_supported(lang_obj):
                return OcrCapabilityReport(
                    availability=OcrAvailability.MISSING_LANGUAGE,
                    languages=langs,
                    max_image_dimension=max_dim,
                    detail=f"language_not_supported:{self._language_tag}",
                )
            return OcrCapabilityReport(
                availability=OcrAvailability.READY,
                languages=langs,
                max_image_dimension=max_dim,
            )
        except Exception as exc:  # noqa: BLE001
            return OcrCapabilityReport(
                availability=OcrAvailability.ACTIVATION_FAILED,
                languages=(),
                max_image_dimension=0,
                detail=str(exc),
            )

    def recognize(
        self,
        bgra_bytes: bytes,
        *,
        width: int,
        height: int,
        origin_phys: tuple[int, int],
    ) -> tuple[RawOcrWord, ...]:
        if sys.platform != "win32":
            raise RuntimeError("WinRtOcrBackend requires Windows")
        import asyncio

        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import (
            BitmapPixelFormat,
            SoftwareBitmap,
        )
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        engine = OcrEngine.try_create_from_language(Language(self._language_tag))
        if engine is None:
            raise RuntimeError(f"WinRT OcrEngine unavailable for {self._language_tag}")

        writer = DataWriter()
        writer.write_bytes(bgra_bytes)
        ibuf = writer.detach_buffer()
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            ibuf, BitmapPixelFormat.BGRA8, width, height
        )
        try:
            async def _run_async() -> object:
                return await engine.recognize_async(bitmap)

            ocr_result = asyncio.run(_run_async())
            ox, oy = origin_phys
            words: list[RawOcrWord] = []
            for line in getattr(ocr_result, "lines", ()):
                for word in getattr(line, "words", ()):
                    r = word.bounding_rect
                    left = ox + round(float(r.x))
                    top = oy + round(float(r.y))
                    right = max(left + 1, left + round(float(r.width)))
                    bottom = max(top + 1, top + round(float(r.height)))
                    words.append(
                        RawOcrWord(
                            text=str(word.text),
                            rect_phys=RectPhys(left, top, right, bottom),
                        )
                    )
            return tuple(words)
        finally:
            bitmap.close()
