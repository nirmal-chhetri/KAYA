"""Unit tests for integrated read-only GuideSessionRunner (Slice 2 Batch 2)."""

from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Mapping

from kaya.brain.client import LlamaServerClient
from kaya.brain.conformal import SplitConformalZoomGate, TemperatureScaler
from kaya.core.coords import MonitorGeometry
from kaya.core.orchestrator import TurnStatus
from kaya.core.schemas import (
    AffordanceNode,
    EffectLevel,
    ExecutionMode,
    ObservationBundle,
    RectPhys,
)
from kaya.guide_runner import GuideSessionRunner, GuideTurnSummary
from kaya.inference_adapter import HttpxLoopbackTransport
from kaya.memory.flight_recorder import FlightRecorder
from kaya.perception.operator_replay import OfflineReplayOperator
from kaya.runtime_adapters import WatchdogShmHaltProbe
from kaya.safety.ledger import AuthLedger, TaskCapabilities
from kaya.safety.policy_shield import load_policy_rules
from kaya.ui.control_pill import ControlPillController
from kaya.ui.overlay_canvas import OverlayController
from kaya.watchdog.shm import (
    SHM_TOTAL_SIZE,
    ArmedState,
    CoreLineWrite,
    init_shm_buffer,
    write_core_line,
)
from kaya.watchdog.win32_watchdog import (
    FakeSignalSink,
    OwnedInputJournal,
    WatchdogConfig,
    WatchdogController,
)


class _Reply:
    def __init__(self, payload: Mapping[str, object]) -> None:
        self.status_code = 200
        self.body = json.dumps(payload).encode("utf-8")
        self.headers: Mapping[str, str] = {"content-type": "application/json"}


class _FakeSession:
    def __init__(self, completions: list[Mapping[str, object]], *, vision: bool = False) -> None:
        self._completions = list(completions)
        self._vision = vision
        self.post_count = 0
        self.payloads: list[dict[str, object]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        content: bytes | None = None,
        timeout: float = 10.0,
    ) -> _Reply:
        _ = (method, headers, timeout)
        if url.endswith("/props"):
            return _Reply(
                {
                    "default_generation_settings": {"n_ctx": 8192 if self._vision else 4096},
                    "modalities": {"vision": self._vision},
                }
            )
        self.post_count += 1
        if content is not None:
            self.payloads.append(json.loads(content.decode("utf-8")))
        return _Reply(self._completions.pop(0))

    def close(self) -> None:
        pass


def _obs(*, protection: str = "PERMITTED", has_auth: bool = False) -> ObservationBundle:
    return ObservationBundle(
        obs_id="obs-runner-1",
        session_id="sess-r1",
        task_id="task-r1",
        source_id="app:consenting_fixture",
        protection=protection,
        epoch_pair=(0, 0),
        turn_gen=0,
        captured_qpc=1000,
        capture_rect_phys=RectPhys(0, 0, 520, 360),
        fg_hwnd=1001,
        fg_pid=4242,
        fg_exe="consenting_fixture.exe",
        fg_title="Consenting Settings",
        fg_verified_origin=None,
        fg_display_address=None,
        is_elevated=False,
        focused_is_password=has_auth,
        has_auth_or_password_screen=has_auth,
        is_secure_or_fullscreen_game=False,
        uia_timed_out=False,
        nodes=(
            AffordanceNode(
                ref="#1",
                source="uia",
                role="CheckBox",
                name="Dark Mode: Off",
                automation_id="toggle_dark_mode",
                help_text="",
                rect_phys=RectPhys(24, 24, 244, 64),
                is_enabled=True,
                is_password=False,
                supports_invoke=True,
            ),
        ),
        frame_lease_id=None,
        thumb_160x90_hash=None,
    )


def _make_runner(
    *,
    observations: tuple[ObservationBundle, ...],
    completions: list[Mapping[str, object]],
    halted: bool = False,
) -> tuple[GuideSessionRunner, _FakeSession, OverlayController, FlightRecorder]:
    sid = b"kaya-runner-sid!"
    shm = bytearray(SHM_TOTAL_SIZE)
    init_shm_buffer(shm, session_id=sid)
    write_core_line(
        shm,
        CoreLineWrite(
            armed_state=ArmedState.GUIDE,
            core_epoch=0,
            inject_active_until_qpc=0,
            expected_cursor_xy=(0, 0),
            esc_allow_until_qpc=0,
            core_heartbeat_qpc=1000,
            active_modifiers_mask=0,
            halt_ack_epoch=0,
        ),
    )
    sink = FakeSignalSink()
    wd = WatchdogController(shm, WatchdogConfig(session_id=sid), sink, OwnedInputJournal())
    wd.on_tick(1000, core_alive=True)
    if halted:
        wd.on_halt_hotkey()

    ledger = AuthLedger()
    ledger.issue_grant(
        TaskCapabilities(
            grant_id="grant-r1",
            session_id="sess-r1",
            task_id="task-r1",
            mode=ExecutionMode.GUIDE,
            allowed_sources=frozenset({"app:consenting_fixture"}),
            allowed_data_classes=frozenset({"ui_text"}),
            allowed_sinks=frozenset({"hud", "model_prompt"}),
            allowed_verbs=frozenset({"mark", "say", "wait", "ask", "done"}),
            allowed_destinations=frozenset(),
            max_effect_level=EffectLevel.PURE_READ,
            max_operations=10,
            expires_ms=60_000,
        )
    )
    session = _FakeSession(completions)
    transport = HttpxLoopbackTransport(host="127.0.0.1", port=8081, api_key="tok-r1", session=session)
    client = LlamaServerClient(host="127.0.0.1", port=8081, api_key="tok-r1", transport=transport)
    overlay = OverlayController()
    pill = ControlPillController()
    recorder = FlightRecorder()
    monitors = (MonitorGeometry(RectPhys(0, 0, 1920, 1080), 0, 0, 1.25),)

    runner = GuideSessionRunner(
        operator=OfflineReplayOperator(observations=observations),
        ledger=ledger,
        rules=load_policy_rules(),
        halt_probe=WatchdogShmHaltProbe(shm, expected_session_id=sid, signal_sink=sink),
        llm_client=client,
        overlay=overlay,
        control_pill=pill,
        flight_recorder=recorder,
        monitors=monitors,
        conformal_gate=SplitConformalZoomGate(scaler=TemperatureScaler(temperature=1.0)),
    )
    return (runner, session, overlay, recorder)


class GuideSessionRunnerTests(unittest.TestCase):
    def test_guide_turn_marks_control_updates_overlay_and_records_trace(self) -> None:
        runner, session, overlay, recorder = _make_runner(
            observations=(_obs(),),
            completions=[
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "mark #1 Dark Mode\n"},
                            "logprobs": {"content": [{"token": "mark", "logprob": -0.02}]},
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 5},
                }
            ],
        )
        res = asyncio.run(
            runner.run_guide_turn(
                grant_id="grant-r1",
                user_goal="Highlight Dark Mode",
                now_ms=1000,
            )
        )
        self.assertIsInstance(res, GuideTurnSummary)
        self.assertIs(res.status, TurnStatus.GUIDE_MARKED)
        self.assertEqual(res.command, "mark #1 Dark Mode")
        self.assertTrue(overlay.state.visible)
        self.assertEqual(overlay.state.target_ref, "#1")
        self.assertEqual(session.post_count, 1)
        self.assertEqual(len(recorder.export_redacted()), 1)

    def test_restricted_observation_and_halted_watchdog_skip_llm_call(self) -> None:
        runner_r, session_r, overlay_r, _ = _make_runner(
            observations=(_obs(protection="RESTRICTED", has_auth=True),),
            completions=[],
        )
        res_r = asyncio.run(
            runner_r.run_guide_turn(grant_id="grant-r1", user_goal="Help", now_ms=1000)
        )
        self.assertIs(res_r.status, TurnStatus.HALTED)
        self.assertEqual(session_r.post_count, 0)
        self.assertFalse(overlay_r.state.visible)

        runner_h, session_h, _, _ = _make_runner(
            observations=(_obs(),),
            completions=[],
            halted=True,
        )
        res_h = asyncio.run(
            runner_h.run_guide_turn(grant_id="grant-r1", user_goal="Help", now_ms=1000)
        )
        self.assertIs(res_h.status, TurnStatus.HALTED)
        self.assertEqual(session_h.post_count, 0)

    def test_conversational_chat_turn_carries_zero_execution_authority(self) -> None:
        runner, session, _, _ = _make_runner(
            observations=(),
            completions=[
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "Dark Mode reduces screen glare."},
                        }
                    ]
                }
            ],
        )
        reply = runner.run_chat_turn(user_message="What does Dark Mode do?", now_ms=1000)
        self.assertIn("Dark Mode", reply)
        self.assertEqual(session.post_count, 1)

    def test_vision_turn_attaches_image_runs_single_zoom_refinement_and_releases_lease(
        self,
    ) -> None:
        from kaya.brain.prompt_builder import ImageAttachmentSpec
        from kaya.guide_runner import FrameImageProvider

        class _FakeImageProvider:
            def __init__(self) -> None:
                self.full_calls: list[str] = []
                self.zoom_calls: list[tuple[str, int, int]] = []
                self.released: list[str] = []

            def encode_full_frame(self, lease_id: str) -> ImageAttachmentSpec | None:
                self.full_calls.append(lease_id)
                return ImageAttachmentSpec(
                    width=520,
                    height=360,
                    data_uri="data:image/jpeg;base64,FULLFRAME",
                )

            def encode_zoom_crop(
                self, lease_id: str, *, x_phys: int, y_phys: int
            ) -> ImageAttachmentSpec | None:
                self.zoom_calls.append((lease_id, x_phys, y_phys))
                return ImageAttachmentSpec(
                    width=384,
                    height=384,
                    data_uri="data:image/jpeg;base64,ZOOMCROP",
                )

            def release_lease(self, lease_id: str) -> None:
                self.released.append(lease_id)

        obs_with_lease = ObservationBundle(
            obs_id="obs-vis-1",
            session_id="sess-r1",
            task_id="task-r1",
            source_id="app:consenting_fixture",
            protection="PERMITTED",
            epoch_pair=(0, 0),
            turn_gen=0,
            captured_qpc=1000,
            capture_rect_phys=RectPhys(0, 0, 520, 360),
            fg_hwnd=1001,
            fg_pid=4242,
            fg_exe="consenting_fixture.exe",
            fg_title="Consenting Settings",
            fg_verified_origin=None,
            fg_display_address=None,
            is_elevated=False,
            focused_is_password=False,
            has_auth_or_password_screen=False,
            is_secure_or_fullscreen_game=False,
            uia_timed_out=False,
            nodes=_obs().nodes,
            frame_lease_id="lease-1-1",
            thumb_160x90_hash=12345,
        )

        sid = b"kaya-runner-vis!"
        shm = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(shm, session_id=sid)
        write_core_line(
            shm,
            CoreLineWrite(
                armed_state=ArmedState.GUIDE,
                core_epoch=0,
                inject_active_until_qpc=0,
                expected_cursor_xy=(0, 0),
                esc_allow_until_qpc=0,
                core_heartbeat_qpc=1000,
                active_modifiers_mask=0,
                halt_ack_epoch=0,
            ),
        )
        wd = WatchdogController(shm, WatchdogConfig(session_id=sid), FakeSignalSink(), OwnedInputJournal())
        wd.on_tick(1000)

        ledger = AuthLedger()
        ledger.issue_grant(
            TaskCapabilities(
                grant_id="grant-vis",
                session_id="sess-r1",
                task_id="task-r1",
                mode=ExecutionMode.GUIDE,
                allowed_sources=frozenset({"app:consenting_fixture"}),
                allowed_data_classes=frozenset({"ui_text", "screen_pixels"}),
                allowed_sinks=frozenset({"hud", "model_prompt"}),
                allowed_verbs=frozenset({"mark", "zoom", "say", "wait", "ask", "done"}),
                allowed_destinations=frozenset(),
                max_effect_level=EffectLevel.PURE_READ,
                max_operations=10,
                expires_ms=60_000,
            )
        )

        session = _FakeSession(
            [
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "zoom 500 500"},
                            "logprobs": {"content": [{"token": "zoom", "logprob": -0.05}]},
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "mark #1 Dark Mode"},
                            "logprobs": {"content": [{"token": "mark", "logprob": -0.02}]},
                        }
                    ]
                },
            ],
            vision=True,
        )
        transport = HttpxLoopbackTransport(
            host="127.0.0.1", port=18080, api_key="secret-tok", session=session
        )
        client = LlamaServerClient(
            host="127.0.0.1", port=18080, api_key="secret-tok", transport=transport
        )
        img_provider = _FakeImageProvider()
        _: FrameImageProvider = img_provider
        overlay = OverlayController()
        runner = GuideSessionRunner(
            operator=OfflineReplayOperator((obs_with_lease,)),
            ledger=ledger,
            rules=load_policy_rules(),
            halt_probe=WatchdogShmHaltProbe(shm, expected_session_id=sid),
            llm_client=client,
            overlay=overlay,
            control_pill=ControlPillController(),
            flight_recorder=FlightRecorder(),
            monitors=(MonitorGeometry(RectPhys(0, 0, 1920, 1080), 0, 0, 1.25),),
            image_provider=img_provider,
        )
        res = asyncio.run(
            runner.run_guide_turn(
                grant_id="grant-vis",
                user_goal="Highlight Dark Mode",
                now_ms=1000,
                need_image=True,
            )
        )
        self.assertIs(res.status, TurnStatus.GUIDE_MARKED)
        self.assertTrue(res.zoom_refined)
        self.assertEqual(res.command, "mark #1 Dark Mode")
        self.assertEqual(session.post_count, 2)
        self.assertEqual(img_provider.full_calls, ["lease-1-1"])
        self.assertEqual(img_provider.zoom_calls, [("lease-1-1", 260, 180)])
        self.assertEqual(img_provider.released, ["lease-1-1"])
        # Verify pass 1 carried full image and pass 2 carried zoom crop with zoom disabled in GBNF
        self.assertIn("FULLFRAME", json.dumps(session.payloads[0]))
        self.assertIn("ZOOMCROP", json.dumps(session.payloads[1]))
        self.assertNotIn('"zoom "', str(session.payloads[1]["grammar"]))
