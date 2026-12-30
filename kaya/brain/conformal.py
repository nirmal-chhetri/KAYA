"""Temperature scaling and Split Conformal ZoomClick abstention gate (AC-34).

Stdlib-only. Computes calibrated sequence confidence from System 1 token logprobs,
permits at most ONE 384 px crop refinement when uncertain with vision enabled,
and abstains (ABSTAIN_ASK) when still uncertain or when error margin overlaps a
nearby/destructive control. Never grants execution authority.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum


class ConformalAction(StrEnum):
    ACCEPT = "accept"
    ZOOM_REFINE = "zoom_refine"
    ABSTAIN_ASK = "abstain_ask"


@dataclass(frozen=True, slots=True)
class ConformalDecision:
    """Output of SplitConformalZoomGate.decide."""

    action: ConformalAction
    calibrated_confidence: float
    threshold: float
    reason_code: str


class TemperatureScaler:
    """Monotonic temperature scaler mapping sequence logprobs to calibrated confidence in (0, 1]."""

    def __init__(self, *, temperature: float = 1.0) -> None:
        if type(temperature) not in (int, float) or not math.isfinite(temperature) or temperature <= 0.0:
            raise ValueError("temperature must be a positive finite float")
        self._temperature = float(temperature)

    @property
    def temperature(self) -> float:
        return self._temperature

    def scale_logprobs(self, logprobs: Sequence[float]) -> float:
        if not logprobs:
            return 0.0
        total = 0.0
        for lp in logprobs:
            if type(lp) not in (int, float) or not math.isfinite(lp) or lp > 0.0:
                raise ValueError(f"invalid logprob value: {lp!r}")
            total += float(lp)
        mean_lp = total / len(logprobs)
        conf = math.exp(mean_lp / self._temperature)
        return max(0.0, min(1.0, conf))


class SplitConformalZoomGate:
    """Split Conformal gate allowing at most one ZoomClick refinement before abstaining."""

    def __init__(
        self,
        *,
        scaler: TemperatureScaler | None = None,
        default_threshold: float = 0.15,
    ) -> None:
        if not (0.0 < default_threshold < 1.0):
            raise ValueError("default_threshold must be in (0, 1)")
        self._scaler = TemperatureScaler() if scaler is None else scaler
        self._threshold = float(default_threshold)
        self._calibrated = False

    @property
    def threshold(self) -> float:
        return self._threshold

    @property
    def is_calibrated(self) -> bool:
        return self._calibrated

    def fit(self, calibration_nonconformity_scores: Sequence[float], *, alpha: float = 0.1) -> float:
        """Compute finite-sample split-conformal quantile q_hat = ceil((n+1)(1-alpha))/n."""
        if not calibration_nonconformity_scores:
            raise ValueError("calibration_nonconformity_scores must be non-empty")
        if not (0.0 < alpha < 1.0):
            raise ValueError("alpha must be in (0, 1)")
        cleaned: list[float] = []
        for score in calibration_nonconformity_scores:
            if type(score) not in (int, float) or not math.isfinite(score) or not (0.0 <= score <= 1.0):
                raise ValueError(f"nonconformity score must be in [0, 1] (got {score!r})")
            cleaned.append(float(score))
        cleaned.sort()
        n = len(cleaned)
        rank = min(n, max(1, math.ceil((n + 1) * (1.0 - alpha))))
        self._threshold = cleaned[rank - 1]
        self._calibrated = True
        return self._threshold

    def decide(
        self,
        *,
        token_logprobs: Sequence[float],
        already_refined: bool,
        vision_enabled: bool,
        nearby_destructive_overlap: bool = False,
    ) -> ConformalDecision:
        """Decide ACCEPT, single-shot ZOOM_REFINE, or ABSTAIN_ASK without granting authority."""
        if type(already_refined) is not bool:
            raise TypeError("already_refined must be a bool")
        if type(vision_enabled) is not bool:
            raise TypeError("vision_enabled must be a bool")
        if type(nearby_destructive_overlap) is not bool:
            raise TypeError("nearby_destructive_overlap must be a bool")

        conf = self._scaler.scale_logprobs(token_logprobs)
        nonconformity = 1.0 - conf

        if nearby_destructive_overlap:
            return ConformalDecision(
                action=ConformalAction.ABSTAIN_ASK,
                calibrated_confidence=conf,
                threshold=self._threshold,
                reason_code="nearby_destructive_overlap",
            )

        if nonconformity <= self._threshold and token_logprobs:
            return ConformalDecision(
                action=ConformalAction.ACCEPT,
                calibrated_confidence=conf,
                threshold=self._threshold,
                reason_code="conformal_accepted",
            )

        if vision_enabled and not already_refined:
            return ConformalDecision(
                action=ConformalAction.ZOOM_REFINE,
                calibrated_confidence=conf,
                threshold=self._threshold,
                reason_code="uncertain_request_single_zoom",
            )

        return ConformalDecision(
            action=ConformalAction.ABSTAIN_ASK,
            calibrated_confidence=conf,
            threshold=self._threshold,
            reason_code="uncertain_after_refinement" if already_refined else "uncertain_no_vision",
        )
