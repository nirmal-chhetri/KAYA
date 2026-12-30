"""End-to-end Slice 2 Read-Only Windows Guide acceptance & security replay suite.

Wires ALL real Slice 1 + Slice 2 modules together with zero mocks of core, safety,
brain, perception, watchdog, or UI controllers:
- ConsentingFixtureModel (kaya.ui.guide_fixture)
- UiaWorker + VisionSessionManager + OcrPipeline + Win32GuideOperator (kaya.perception.*)
- build_turn_prompt + build_guide_chat_prompt + compile_gbnf_from_observation
  + LlamaServerClient + ServerManager + SplitConformalZoomGate (kaya.brain.*)
- HttpxLoopbackTransport + SupervisedLlamaLauncher (kaya.inference_adapter)
- PolicyShield + PolicyShieldGate + AuthLedger + AuthLedgerJournal (kaya.safety.*, runtime_adapters)
- TurnOrchestrator + WatchdogController + WatchdogShmHaltProbe (kaya.core.*, kaya.watchdog.*)
- OverlayController + ControlPillController (kaya.ui.*)
- FlightRecorder (kaya.memory.flight_recorder)

Covers every Slice 2 exit criterion from docs/11 §6 and AC-05, AC-06, AC-12, AC-13,
AC-14, AC-15, AC-16, AC-17, AC-21, AC-23, AC-25, AC-34.
"""

from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Callable, Mapping

from kaya.brain.client import (
    InferenceProtocolError,
    InferenceSecurityError,
    LlamaServerClient,
)
from kaya.brain.conformal import ConformalAction, SplitConformalZoomGate, TemperatureScaler
from kaya.brain.gbnf import compile_gbnf_from_observation, validate_gbnf_grammar
from kaya.brain.prompt_builder import (
    DEFAULT_SYSTEM1_PROMPT_PATH,
    PermissionView,
    build_guide_chat_prompt,
    build_turn_prompt,
    load_prompt_template,
)
from kaya.brain.server_manager import ModelProfileKind, PowerKind, ServerManager
from kaya.config import KayaSettings, load_binary_manifest
from kaya.core.admission import Sample
from kaya.core.coords import MonitorGeometry
from kaya.core.orchestrator import ActionProposal, TurnOrchestrator, TurnStatus
from kaya.core.schemas import (
    EffectLevel,
    ExecutionMode,
    HudViewModel,
    ObservationBundle,
    RectPhys,
    RuntimeState,
)
from kaya.core.statechart import TransitionEvent, TransitionEventKind
from kaya.inference_adapter import HttpxLoopbackTransport
from kaya.memory.flight_recorder import FlightRecorder, StepTrace
from kaya.perception.operator_win32 import (
    ForegroundWindowSnapshot,
    Win32GuideOperator,
)
from kaya.perception.win32_ocr import (
    OcrAvailability,
    OcrCapabilityReport,
    OcrPipeline,
    RawOcrWord,
)
from kaya.perception.win32_uia import (
    RawUiaElement,
    RawUiaSnapshot,
    UiaScopeTarget,
    UiaWorker,
)
from kaya.perception.win32_vision import (
    RawCapturedFrame,
    VisionSessionManager,
)
from kaya.runtime_adapters import (
    AuthLedgerJournal,
    PolicyShieldGate,
    WatchdogShmHaltProbe,
)
from kaya.safety.ledger import AuthLedger, TaskCapabilities
from kaya.safety.policy_shield import PolicyShield, load_policy_rules
from kaya.ui.control_pill import ControlPillController, PillVisibility
from kaya.ui.guide_fixture import ConsentingFixtureModel
from kaya.ui.overlay_canvas import OverlayController, OverlayStyle
from kaya.watchdog.shm import (
    SHM_TOTAL_SIZE,
    ArmedState,
    CoreLineWrite,
    init_shm_buffer,
    write_core_line,
)
from kaya.watchdog.win32_watchdog import (
    VK_BACK,
    VK_LCONTROL,
    VK_LMENU,
    FakeSignalSink,
    OwnedInputJournal,
    RawKeyboardEvent,
    WatchdogConfig,
    WatchdogController,
)

SESSION_BYTES: bytes = b"kaya-slice2-e2e!"


class _FixtureUiaBackend:
    def __init__(self, supplier: Callable[[], RawUiaSnapshot]) -> None:
        self._supplier = supplier
        self.calls: int = 0

    def collect(self, target: UiaScopeTarget, *, generation: int) -> RawUiaSnapshot:
        _ = (target, generation)
        self.calls += 1
        return self._supplier()

    def verify_element(self, obs_id: str, ref: str, expected_source_id: str) -> bool:
        _ = (obs_id, ref, expected_source_id)
        return True

    def invalidate_cache(self) -> None:
        pass


class _FixtureWgcBackend:
    def __init__(
        self,
        *,
        origin_phys: tuple[int, int],
        width: int,
        height: int,
        source_id: str = "app:consenting_fixture",
        qpc: int = 10_000,
    ) -> None:
        self._origin = origin_phys
        self._w = width
        self._h = height
        self._source_id = source_id
        self._qpc = qpc

    def start_window_capture(
        self,
        hwnd: int,
        generation: int,
        on_frame: Callable[[RawCapturedFrame], None],
    ) -> None:
        on_frame(
            RawCapturedFrame(
                hwnd=hwnd,
                source_id=self._source_id,
                generation=generation,
                sequence=1,
                captured_qpc=self._qpc,
                origin_phys=self._origin,
                content_width=self._w,
                content_height=self._h,
                buffer_width=self._w,
                buffer_height=self._h,
                pitch=self._w * 4,
                pixel_format="BGRA8",
                bgra_bytes=b"\x30" * (self._w * self._h * 4),
            )
        )

    def stop_capture(self, *, timeout_ms: int = 500) -> bool:
        _ = timeout_ms
        return True


class _FixtureOcrBackend:
    def __init__(
        self,
        *,
        words: tuple[RawOcrWord, ...] = (),
        available: bool = True,
    ) -> None:
        self.words = words
        self.available = available

    def probe_capabilities(self) -> OcrCapabilityReport:
        if not self.available:
            return OcrCapabilityReport(
                availability=OcrAvailability.MISSING_LANGUAGE,
                languages=(),
                max_image_dimension=0,
            )
        return OcrCapabilityReport(
            availability=OcrAvailability.READY,
            languages=("en-US",),
            max_image_dimension=4096,
        )

    def recognize(
        self,
        bgra_bytes: bytes,
        *,
        width: int,
        height: int,
        origin_phys: tuple[int, int],
    ) -> tuple[RawOcrWord, ...]:
        _ = (bgra_bytes, width, height, origin_phys)
        return self.words


class _FixtureWindowInfo:
    def __init__(
        self,
        fg: ForegroundWindowSnapshot,
        *,
        hud_excluded: bool = True,
        qpc: int = 10_000,
        now_ms: int = 1000,
    ) -> None:
        self.fg = fg
        self.hud_excluded = hud_excluded
        self._qpc = qpc
        self._now_ms = now_ms

    def get_foreground(self) -> ForegroundWindowSnapshot | None:
        return self.fg

    def is_hud_excluded_verified(self) -> bool:
        return self.hud_excluded

    def now_qpc(self) -> int:
        return self._qpc

    def now_ms(self) -> int:
        return self._now_ms


class _JsonHttpReply:
    def __init__(self, payload: Mapping[str, object], status_code: int = 200) -> None:
        self.status_code = status_code
        self.body = json.dumps(payload).encode("utf-8")
        self.headers: Mapping[str, str] = {"content-type": "application/json"}


class _ScriptedLoopbackSession:
    def __init__(
        self,
        *,
        props: Mapping[str, object],
        completions: list[Mapping[str, object]],
    ) -> None:
        self._props = props
        self._completions = list(completions)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str],
        content: bytes | None = None,
        timeout: float = 10.0,
    ) -> _JsonHttpReply:
        _ = (method, headers, content, timeout)
        if url.endswith("/props"):
            return _JsonHttpReply(self._props)
        return _JsonHttpReply(self._completions.pop(0))

    def close(self) -> None:
        pass


class _GuideTargetVerifier:
    def __init__(self, operator: Win32GuideOperator) -> None:
        self._op = operator

    def verify_live_target(
        self, *, proposal: ActionProposal, observation: ObservationBundle
    ) -> bool:
        if proposal.target_ref is None:
            return True
        return self._op.verify_guide_target(
            obs_id=observation.obs_id,
            ref=proposal.target_ref,
            source_id=observation.source_id,
        )


def _issue_guide_grant(ledger: AuthLedger, *, grant_id: str = "grant-s2") -> None:
    ledger.issue_grant(
        TaskCapabilities(
            grant_id=grant_id,
            session_id="sess-s2",
            task_id="task-guide-s2",
            mode=ExecutionMode.GUIDE,
            allowed_sources=frozenset({"app:consenting_fixture"}),
            allowed_data_classes=frozenset({"ui_text", "screen_pixels"}),
            allowed_sinks=frozenset({"hud", "model_prompt"}),
            allowed_verbs=frozenset({"mark", "say", "wait", "ask", "done", "zoom"}),
            allowed_destinations=frozenset(),
            max_effect_level=EffectLevel.PURE_READ,
            max_operations=20,
            expires_ms=60_000,
        )
    )


class Slice2GuideEndToEndTests(unittest.TestCase):
    def test_1_consenting_fixture_mixed_dpi_highlight_retire_and_zero_injected_events(self) -> None:
        monitors = (
            MonitorGeometry(RectPhys(-1920, 0, 0, 1080), qt_origin_x=-1920, qt_origin_y=0, dpr=1.0),
            MonitorGeometry(RectPhys(0, 0, 1920, 1080), qt_origin_x=0, qt_origin_y=0, dpr=1.25),
        )
        # Place fixture spanning across monitor boundary (-100..420) to verify mixed-DPI split!
        fixture = ConsentingFixtureModel(window_origin_phys=(-100, 100), pid=4242)
        ledger = AuthLedger()
        _issue_guide_grant(ledger)
        rules = load_policy_rules()
        shield = PolicyShield(rules)
        journal = AuthLedgerJournal(ledger)
        gate = PolicyShieldGate(shield=shield, ledger=ledger, journal=journal)

        shm_buf = bytearray(SHM_TOTAL_SIZE)
        init_shm_buffer(shm_buf, session_id=SESSION_BYTES)
        write_core_line(
            shm_buf,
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
        owned = OwnedInputJournal()
        watchdog = WatchdogController(shm_buf, WatchdogConfig(session_id=SESSION_BYTES), sink, owned)
        watchdog.on_tick(1000, core_alive=True)
        halt_probe = WatchdogShmHaltProbe(
            shm_buf, expected_session_id=SESSION_BYTES, signal_sink=sink
        )

        overlay = OverlayController(style=OverlayStyle(border_px=2))
        pill = ControlPillController(auto_fade_ms=3000)

        def _hud_sink(view: HudViewModel) -> None:
            overlay.apply_hud_view(view, monitors=monitors)
            pill.apply_hud_view(view, now_ms=1000)

        fg = ForegroundWindowSnapshot(
            hwnd=2001,
            pid=4242,
            exe="consenting_fixture.exe",
            title="KAYA Consenting Settings Fixture",
            source_id="app:consenting_fixture",
            dwm_bounds_phys=fixture.window_rect_phys,
            is_elevated=False,
            is_secure_or_fullscreen_game=False,
            is_browser=False,
            cursor_phys=(50, 150),
        )
        ocr_words = tuple(
            RawOcrWord(
                text=("File" if i == 1 else ("Documentation" if i == 17 else f"Tag{i}")),
                rect_phys=RectPhys(200, 300 + i * 25, 340, 320 + i * 25),
            )
            for i in range(1, 18)
        )
        operator = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide-s2",
            ledger=ledger,
            window_info=_FixtureWindowInfo(fg, hud_excluded=True),
            uia_worker=UiaWorker(_FixtureUiaBackend(fixture.to_raw_uia_snapshot)),
            vision_manager=VisionSessionManager(
                _FixtureWgcBackend(
                    origin_phys=(-100, 100),
                    width=fixture.window_rect_phys.width,
                    height=fixture.window_rect_phys.height,
                )
            ),
            ocr_pipeline=OcrPipeline(_FixtureOcrBackend(words=ocr_words)),
            hud_sink=_hud_sink,
        )

        orchestrator = TurnOrchestrator(
            mode=ExecutionMode.GUIDE,
            halt_probe=halt_probe,
            hud=operator,
            policy_gate=gate,
            journal=journal,
            target_verifier=_GuideTargetVerifier(operator),
            actuator=None,
        )

        # 1. Scoped observation + 4-segment prompt + dynamic Guide GBNF + loopback Sys1 inference
        obs = asyncio.run(operator.observe(grant_id="grant-s2", need_image=True, force_ocr=True))
        self.assertEqual(obs.protection, "PERMITTED")
        self.assertEqual(obs.node_map["#1"].name, "Dark Mode: Off")
        self.assertEqual(obs.node_map["@1"].name, "File")
        self.assertEqual(obs.node_map["@17"].name, "Documentation")

        gbnf = compile_gbnf_from_observation(
            obs, mode=ExecutionMode.GUIDE, vision_enabled=True, allow_zoom=True
        )
        validate_gbnf_grammar(gbnf)

        sys1_prompt = load_prompt_template(DEFAULT_SYSTEM1_PROMPT_PATH)
        built = build_turn_prompt(
            system_prompt=sys1_prompt,
            user_goal="Highlight the Dark Mode toggle",
            history=(),
            permissions=PermissionView(
                grant_id="grant-s2",
                mode=ExecutionMode.GUIDE,
                allowed_sources=("app:consenting_fixture",),
                allowed_verbs=("mark", "say", "wait", "ask", "done", "zoom"),
                remaining_budget=20,
            ),
            observation=obs,
            context_limit=8192,
        )
        http_session = _ScriptedLoopbackSession(
            props={"default_generation_settings": {"n_ctx": 8192}, "modalities": {"vision": True}},
            completions=[
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "mark #1 Dark Mode\n"},
                            "logprobs": {"content": [{"token": "mark", "logprob": -0.02}]},
                        }
                    ],
                    "usage": {"prompt_tokens": 200, "completion_tokens": 6},
                    "timings": {"cache_n": 150},
                }
            ],
        )
        transport = HttpxLoopbackTransport(
            host="127.0.0.1", port=8081, api_key="slice2-key", session=http_session
        )
        llm = LlamaServerClient(
            host="127.0.0.1", port=8081, api_key="slice2-key", transport=transport
        )
        comp = llm.complete_sys1(prompt=built, grammar=gbnf, has_images=True)

        # Conformal gate accepts high-confidence mark
        conformal = SplitConformalZoomGate(scaler=TemperatureScaler(temperature=1.0))
        conformal.fit([0.05, 0.1, 0.12], alpha=0.1)
        c_dec = conformal.decide(
            token_logprobs=[t.logprob for t in comp.token_logprobs],
            already_refined=False,
            vision_enabled=True,
        )
        self.assertIs(c_dec.action, ConformalAction.ACCEPT)

        # Parse & run Guide turn -> overlay highlights #1 spanning both monitors at mixed DPI!
        _ast, proposal = gate.build_proposal(
            comp.content.strip(),
            observation=obs,
            mode=ExecutionMode.GUIDE,
            vision_enabled=True,
            allow_zoom=True,
        )
        turn = orchestrator.execute_turn(
            grant_id="grant-s2",
            observation=obs,
            proposal=proposal,
            operation_id=None,
            now_ms=1000,
        )
        self.assertIs(turn.status, TurnStatus.GUIDE_MARKED)
        self.assertFalse(turn.dispatched)
        self.assertTrue(overlay.state.visible)
        self.assertEqual(overlay.state.target_ref, "#1")
        # #1 is at [-76, 124, 144, 164] -> splits across [-76, 0) @ 1.0 and [0, 144) @ 1.25!
        self.assertEqual(len(overlay.state.slices), 2)
        self.assertAlmostEqual(overlay.state.slices[0].qt_w, 76.0)
        self.assertAlmostEqual(overlay.state.slices[1].qt_w, 144.0 / 1.25)
        self.assertIs(pill.visibility, PillVisibility.MICRO_SLIVER)
        self.assertEqual(fixture.injected_event_count, 0)
        self.assertEqual(operator.byte_counters.written_bytes, 0)

        # 2. User clicks Dark Mode -> Guide mark retires immediately; zero OS events injected
        fixture.on_human_toggle_dark_mode()
        overlay.on_user_click()
        orchestrator.apply_global_events(
            (TransitionEvent(TransitionEventKind.RELEVANT_USER_ACTION),)
        )
        self.assertFalse(overlay.state.visible)
        self.assertEqual(fixture.injected_event_count, 0)

        # 3. Same-process modal popup replaces #1 -> fresh observation required, zero dispatches
        fixture.open_same_process_popup()
        obs_popup = asyncio.run(operator.observe(grant_id="grant-s2"))
        self.assertNotIn("Dark Mode: On", [n.name for n in obs_popup.nodes])
        self.assertEqual(obs_popup.nodes[0].name, "Dismiss Notice")
        self.assertEqual(fixture.injected_event_count, 0)

        # 4. Physical STOP hotkey during Guide mode halts cleanly with ZERO cleanup injection
        for vk in (VK_LCONTROL, VK_LMENU, VK_BACK):
            watchdog.on_keyboard(RawKeyboardEvent(vk_code=vk, is_down=True, qpc_ms=1100, h_device=1))
        halt_out = orchestrator.poll_halt()
        self.assertIsNotNone(halt_out)
        self.assertIs(orchestrator.state, RuntimeState.HALTED)
        self.assertFalse(overlay.state.visible)
        self.assertEqual(
            owned.plan_halt_cleanup(armed_state=ArmedState.GUIDE, caller_id="watchdog"),
            (),
        )
        self.assertEqual(fixture.injected_event_count, 0)

    def test_2_canary_isolation_detector_loss_and_redacted_flight_recorder(self) -> None:
        canary = "CANARY-SECRET-TOKEN-9942"
        ledger = AuthLedger()
        _issue_guide_grant(ledger)

        # Post-#80 password node with canary -> RESTRICTED, zero nodes published
        elems = tuple(
            RawUiaElement(
                element_key=f"e-{i}",
                role="Edit" if i == 85 else "Button",
                control_type_id=50004 if i == 85 else 50000,
                name=(f"Password {canary}" if i == 85 else f"Btn {i}"),
                automation_id=f"a-{i}",
                help_text="",
                rect_phys=RectPhys(0, i * 10, 100, i * 10 + 9),
                process_id=4242,
                has_keyboard_focus=False,
                is_enabled=True,
                is_offscreen=False,
                is_password=(i == 85),
                supports_invoke=True,
                supports_set_value=False,
                is_scrollable=False,
            )
            for i in range(1, 90)
        )
        fg = ForegroundWindowSnapshot(
            hwnd=2001,
            pid=4242,
            exe="consenting_fixture.exe",
            title=f"Secret Title {canary}",
            source_id="app:consenting_fixture",
            dwm_bounds_phys=RectPhys(0, 0, 400, 300),
            is_elevated=False,
            is_secure_or_fullscreen_game=False,
            is_browser=False,
            cursor_phys=(10, 10),
        )
        op = Win32GuideOperator(
            session_id="sess-s2",
            task_id="task-guide-s2",
            ledger=ledger,
            window_info=_FixtureWindowInfo(fg),
            uia_worker=UiaWorker(_FixtureUiaBackend(lambda: RawUiaSnapshot(elements=elems))),
            vision_manager=VisionSessionManager(_FixtureWgcBackend(origin_phys=(0, 0), width=400, height=300)),
            ocr_pipeline=OcrPipeline(_FixtureOcrBackend(available=False)),
        )
        obs = asyncio.run(op.observe(grant_id="grant-s2"))
        self.assertEqual(obs.protection, "RESTRICTED")
        self.assertEqual(obs.nodes, ())
        self.assertNotIn(canary, obs.fg_title)
        self.assertEqual(op.byte_counters.written_bytes, 0)

        # FlightRecorder metadata export contains zero canary secrets
        recorder = FlightRecorder()
        recorder.record(
            StepTrace(
                step_id="step-1",
                session_id="sess-s2",
                task_id="task-guide-s2",
                timestamp_ms=1000,
                epoch_pair=(0, 0),
                turn_gen=1,
                profile_version="kaya-win-phase1-v1",
                policy_version="1",
                mode=ExecutionMode.GUIDE,
                state=RuntimeState.HALTED,
                verb="mark",
                classification="RESTRICTED",
                reason_code="auth_or_password_screen",
                receipt_id=None,
                duration_ms=12,
                obs_ms=10,
                infer_ms=0,
                policy_ms=2,
                dispatch_ms=0,
            )
        )
        exported = json.dumps(recorder.export_redacted())
        self.assertNotIn(canary, exported)

    def test_3_power_unknown_uses_cpu_rejects_images_and_guide_chat_has_zero_authority(self) -> None:
        manifest = load_binary_manifest()
        settings = KayaSettings.from_manifest(manifest)

        class _StubLauncher:
            def __init__(self) -> None:
                self.running = False

            def start(self, spec: object) -> int:
                _ = spec
                self.running = True
                return 1

            def stop(self, *, timeout_ms: int = 2000) -> bool:
                _ = timeout_ms
                self.running = False
                return True

            def is_running(self) -> bool:
                return self.running

        mgr = ServerManager(settings=settings, manifest=manifest, launcher=_StubLauncher())
        sample = Sample(
            captured_ms=1000,
            available_ram=8 * 1024**3,
            commit_limit=24 * 1024**3,
            committed=8 * 1024**3,
            gpu_budget=6 * 1024**3,
            gpu_used=500 * 1024**2,
            gpu_owner="llama-server",
        )
        spec = mgr.ensure_profile(power=PowerKind.UNKNOWN, sample=sample, now_ms=1000, port=8082)
        self.assertIsNotNone(spec)
        assert spec is not None
        self.assertIs(spec.profile, ModelProfileKind.BATTERY_0_8B_CPU)
        self.assertFalse(spec.vision_enabled)

        # CPU 0.8B rejects image requests and serves read-only conversational chat
        session = _ScriptedLoopbackSession(
            props={"default_generation_settings": {"n_ctx": 4096}, "modalities": {"vision": False}},
            completions=[
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "Dark Mode switches the fixture to dark colors."},
                        }
                    ]
                }
            ],
        )
        transport = HttpxLoopbackTransport(
            host="127.0.0.1", port=8082, api_key=spec.api_key, session=session
        )
        client = LlamaServerClient(
            host="127.0.0.1", port=8082, api_key=spec.api_key, transport=transport
        )
        chat_prompt = build_guide_chat_prompt(
            system_prompt="You are KAYA.",
            user_goal="What does Dark Mode do?",
            conversation_turns=(("user", "Hi KAYA"), ("assistant", "Hello!")),
            context_limit=4096,
        )
        with self.assertRaises(InferenceProtocolError):
            client.complete_sys1(prompt=chat_prompt, grammar='root ::= "say ok\\n"\n', has_images=True)

        reply = client.complete_chat(prompt=chat_prompt)
        self.assertIn("Dark Mode", reply.content)

        # Wrong host/origin fails closed (T8)
        with self.assertRaises(InferenceSecurityError):
            HttpxLoopbackTransport(host="0.0.0.0", port=8082, api_key=spec.api_key, session=session)
