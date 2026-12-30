"""Unit tests for pure inference client, server manager, and conformal ZoomClick gate."""

from __future__ import annotations

import pathlib
import unittest
from collections.abc import Mapping

from kaya.brain.client import (
    InferenceProtocolError,
    InferenceSecurityError,
    LlamaServerClient,
    build_sys1_request,
    build_sys2_request,
    parse_chat_completion,
    parse_server_props,
    validate_loopback_endpoint,
)
from kaya.brain.conformal import (
    ConformalAction,
    SplitConformalZoomGate,
    TemperatureScaler,
)
from kaya.brain.prompt_builder import (
    BuiltPrompt,
    PromptTokenBudget,
)
from kaya.brain.server_manager import (
    ModelProfileKind,
    PowerKind,
    ServerManager,
    build_llama_server_args,
)
from kaya.config import KayaSettings, load_binary_manifest
from kaya.core.admission import Sample


def _dummy_prompt() -> BuiltPrompt:
    return BuiltPrompt(
        messages=(
            {"role": "system", "content": "System"},
            {"role": "user", "content": "Highlight #1"},
        ),
        budget=PromptTokenBudget(
            context_limit=4096,
            system_tokens=10,
            goal_tokens=10,
            history_tokens=0,
            permission_tokens=10,
            observation_tokens=10,
            image_tokens=0,
            response_reserve=96,
            total_tokens=136,
            dropped_history_turns=0,
        ),
    )


class _FakeTransport:
    def __init__(
        self,
        *,
        props_response: Mapping[str, object],
        completion_response: Mapping[str, object],
    ) -> None:
        self.props_response = props_response
        self.completion_response = completion_response
        self.last_post_payload: Mapping[str, object] | None = None
        self.last_headers: Mapping[str, str] | None = None

    def get_json(
        self, path: str, *, headers: Mapping[str, str], timeout_s: float
    ) -> Mapping[str, object]:
        _ = (path, timeout_s)
        self.last_headers = dict(headers)
        return self.props_response

    def post_json(
        self,
        path: str,
        *,
        payload: Mapping[str, object],
        headers: Mapping[str, str],
        timeout_s: float,
    ) -> Mapping[str, object]:
        _ = (path, timeout_s)
        self.last_post_payload = dict(payload)
        self.last_headers = dict(headers)
        return self.completion_response


class _FakeLauncher:
    def __init__(self, *, stop_ok: bool = True) -> None:
        self.stop_ok = stop_ok
        self.events: list[str] = []
        self._running = False
        self.gen = 0

    def start(self, spec: object) -> int:
        _ = spec
        self.gen += 1
        self._running = True
        self.events.append(f"start:{self.gen}")
        return self.gen

    def stop(self, *, timeout_ms: int = 2000) -> bool:
        _ = timeout_ms
        self.events.append("stop")
        if self.stop_ok:
            self._running = False
        return self.stop_ok

    def is_running(self) -> bool:
        return self._running


class BrainClientTests(unittest.TestCase):
    def test_loopback_endpoint_validation_rejects_non_loopback_and_bad_keys(self) -> None:
        self.assertEqual(
            validate_loopback_endpoint("127.0.0.1", 8081, "secret-token-123"),
            "http://127.0.0.1:8081",
        )
        for bad_host in ("0.0.0.0", "localhost", "::1", "192.168.1.5", "127.0.0.2"):
            with self.assertRaises(InferenceSecurityError):
                validate_loopback_endpoint(bad_host, 8081, "secret-token-123")
        with self.assertRaises(InferenceSecurityError):
            validate_loopback_endpoint("127.0.0.1", 80, "secret-token-123")
        with self.assertRaises(InferenceSecurityError):
            validate_loopback_endpoint("127.0.0.1", 8081, "")
        with self.assertRaises(InferenceSecurityError):
            validate_loopback_endpoint("127.0.0.1", 8081, "bad\r\ntoken")

    def test_sys1_sys2_payloads_props_and_cpu_image_rejection(self) -> None:
        prompt = _dummy_prompt()
        req1 = build_sys1_request(prompt=prompt, grammar='root ::= "say ok\\n"\n')
        self.assertIs(req1["stream"], False)
        self.assertEqual(req1["id_slot"], 0)
        self.assertIs(req1["cache_prompt"], True)
        self.assertEqual(req1["chat_template_kwargs"], {"enable_thinking": False})
        self.assertIs(req1["logprobs"], True)
        self.assertEqual(req1["top_logprobs"], 5)
        self.assertIs(req1["post_sampling_probs"], False)
        self.assertEqual(req1["max_tokens"], 96)

        req2 = build_sys2_request(prompt=prompt)
        self.assertIs(req2["stream"], False)
        self.assertNotIn("grammar", req2)
        self.assertEqual(req2["max_tokens"], 352)
        self.assertEqual(req2["chat_template_kwargs"], {"enable_thinking": True})

        props = parse_server_props(
            {
                "default_generation_settings": {"n_ctx": 4096},
                "modalities": {"vision": False},
                "model_alias": "qwen3.5-0.8b",
            }
        )
        self.assertEqual(props.n_ctx, 4096)
        self.assertFalse(props.vision_enabled)

        # CPU text-only server MUST reject image requests
        transport = _FakeTransport(
            props_response={
                "default_generation_settings": {"n_ctx": 4096},
                "modalities": {"vision": False},
            },
            completion_response={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "mark #1 Dark Mode\n"},
                        "logprobs": {
                            "content": [
                                {"token": "mark", "logprob": -0.05, "top_logprobs": [{"token": "mark", "logprob": -0.05}]}
                            ]
                        },
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 5},
                "timings": {"cache_n": 100},
            },
        )
        client = LlamaServerClient(
            host="127.0.0.1",
            port=8081,
            api_key="session-key-xyz",
            transport=transport,
        )
        with self.assertRaises(InferenceProtocolError):
            client.complete_sys1(
                prompt=prompt,
                grammar='root ::= "mark #1 Dark Mode\\n"\n',
                has_images=True,
            )

        res = client.complete_sys1(
            prompt=prompt,
            grammar='root ::= "mark #1 Dark Mode\\n"\n',
            has_images=False,
        )
        self.assertEqual(res.content, "mark #1 Dark Mode\n")
        self.assertEqual(res.cache_n, 100)
        self.assertEqual(len(res.token_logprobs), 1)
        assert transport.last_headers is not None
        self.assertEqual(transport.last_headers["Authorization"], "Bearer session-key-xyz")

    def test_parse_completion_rejects_truncation_and_leaked_thinking(self) -> None:
        with self.assertRaises(InferenceProtocolError):
            parse_chat_completion(
                {"choices": [{"finish_reason": "length", "message": {"content": "mark #1"}}]}
            )
        with self.assertRaises(InferenceProtocolError):
            parse_chat_completion(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {"content": "<think>secret</think>\nmark #1 Dark Mode"},
                        }
                    ]
                },
                allow_thinking=False,
            )
        # C3: allow_thinking=True still rejects unclosed <think> or empty post-</think> command
        with self.assertRaises(InferenceProtocolError):
            parse_chat_completion(
                {"choices": [{"finish_reason": "stop", "message": {"content": "<think>unclosed"}}]},
                allow_thinking=True,
            )
        with self.assertRaises(InferenceProtocolError):
            parse_chat_completion(
                {"choices": [{"finish_reason": "stop", "message": {"content": "<think>only thought</think>   "}}]},
                allow_thinking=True,
            )

        # C3: Image tokens in prompt.budget or image_url parts rejected on CPU even if has_images=False
        img_prompt = BuiltPrompt(
            messages=(
                {"role": "system", "content": "Sys"},
                {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]},
            ),
            budget=PromptTokenBudget(4096, 10, 10, 0, 10, 10, 160, 96, 296, 0),
        )
        cpu_transport = _FakeTransport(
            props_response={"default_generation_settings": {"n_ctx": 4096}, "modalities": {"vision": False}},
            completion_response={"choices": [{"finish_reason": "stop", "message": {"content": "say ok"}}]},
        )
        cpu_client = LlamaServerClient(host="127.0.0.1", port=8081, api_key="key-1", transport=cpu_transport)
        with self.assertRaises(InferenceProtocolError):
            cpu_client.complete_sys1(prompt=img_prompt, grammar='root ::= "say ok\\n"\n', has_images=False)
        with self.assertRaises(InferenceProtocolError):
            cpu_client.complete_sys2(prompt=img_prompt)


class ServerManagerTests(unittest.TestCase):
    def test_cli_builder_omits_no_mlock_and_rejects_fa_off_with_quantized_v(self) -> None:
        manifest = load_binary_manifest()
        settings = KayaSettings.from_manifest(manifest)

        cuda_spec = build_llama_server_args(
            settings=settings,
            manifest=manifest,
            profile=ModelProfileKind.AC_4B_CUDA,
            port=8081,
            api_key="sess-key-1",
        )
        self.assertEqual(cuda_spec.executable, pathlib.Path(r"D:\Models\AutoControl\bin\cuda\llama-server.exe"))
        self.assertNotIn("--no-mlock", cuda_spec.args)
        self.assertIn("--mmproj", cuda_spec.args)
        self.assertIn("-fa", cuda_spec.args)
        self.assertTrue(cuda_spec.vision_enabled)

        cpu_spec = build_llama_server_args(
            settings=settings,
            manifest=manifest,
            profile=ModelProfileKind.BATTERY_0_8B_CPU,
            port=8082,
            api_key="sess-key-2",
        )
        self.assertEqual(cpu_spec.executable, pathlib.Path(r"D:\Models\AutoControl\bin\cpu\llama-server.exe"))
        self.assertNotIn("--no-mlock", cpu_spec.args)
        self.assertNotIn("--mmproj", cpu_spec.args)
        self.assertIn("4096", cpu_spec.args)
        self.assertFalse(cpu_spec.vision_enabled)

        # -fa off + quantized V cache is forbidden (docs/08 §3)
        with self.assertRaises(ValueError):
            build_llama_server_args(
                settings=settings,
                manifest=manifest,
                profile=ModelProfileKind.AC_4B_CUDA,
                port=8081,
                api_key="sess-key-1",
                flash_attn=False,
                cache_type_k="q8_0",
                cache_type_v="q8_0",
            )

        # Minor 1: Missing required artifact in manifest fails closed
        from kaya.config import ArtifactEntry, BinaryManifest

        incomplete_manifest = BinaryManifest(
            schema_version=1,
            artifact_root=manifest.artifact_root,
            llama_cpp_build=manifest.llama_cpp_build,
            cpu_dir_cuda_dll_count=0,
            cpu_dir_cuda_dlls=(),
            artifacts=(
                ArtifactEntry(
                    path="bin/cpu/llama-server.exe",
                    expected_bytes=1024,
                    expected_sha256="a" * 64,
                ),
            ),
        )
        with self.assertRaises(ValueError):
            build_llama_server_args(
                settings=settings,
                manifest=incomplete_manifest,
                profile=ModelProfileKind.BATTERY_0_8B_CPU,
                port=8082,
                api_key="sess-key-2",
            )

    def test_power_selection_downgrade_stops_before_launch_and_unknown_uses_cpu(self) -> None:
        manifest = load_binary_manifest()
        settings = KayaSettings.from_manifest(manifest)
        launcher = _FakeLauncher(stop_ok=True)
        mgr = ServerManager(settings=settings, manifest=manifest, launcher=launcher, cooldown_ms=5000)

        rich_sample = Sample(
            captured_ms=1000,
            available_ram=8 * 1024**3,
            commit_limit=24 * 1024**3,
            committed=8 * 1024**3,
            gpu_budget=6 * 1024**3,
            gpu_used=500 * 1024**2,
            gpu_owner="llama-server",
        )
        # UNKNOWN power MUST select conservative CPU profile
        self.assertIs(
            mgr.select_profile(power=PowerKind.UNKNOWN, sample=rich_sample, now_ms=1000),
            ModelProfileKind.BATTERY_0_8B_CPU,
        )
        # AC starts CUDA 4B
        spec_ac = mgr.ensure_profile(power=PowerKind.AC, sample=rich_sample, now_ms=1000, port=8081)
        self.assertIsNotNone(spec_ac)
        assert spec_ac is not None
        self.assertIs(spec_ac.profile, ModelProfileKind.AC_4B_CUDA)

        # Stale sample at now_ms=7000 (captured_ms=1000, age 6000 > 5000) blocks admission
        self.assertIs(
            mgr.select_profile(power=PowerKind.BATTERY, sample=rich_sample, now_ms=7000),
            ModelProfileKind.UNAVAILABLE,
        )

        # Fresh sample at now_ms=7000 downgrades to BATTERY and stops CUDA BEFORE starting CPU
        fresh_sample = Sample(
            captured_ms=7000,
            available_ram=8 * 1024**3,
            commit_limit=24 * 1024**3,
            committed=8 * 1024**3,
            gpu_budget=6 * 1024**3,
            gpu_used=500 * 1024**2,
            gpu_owner="llama-server",
        )
        spec_bat = mgr.ensure_profile(
            power=PowerKind.BATTERY, sample=fresh_sample, now_ms=7000, port=8082
        )
        self.assertIsNotNone(spec_bat)
        assert spec_bat is not None
        self.assertIs(spec_bat.profile, ModelProfileKind.BATTERY_0_8B_CPU)
        self.assertEqual(launcher.events, ["start:1", "stop", "start:2"])

        # Missing sample blocks admission
        self.assertIs(
            mgr.select_profile(power=PowerKind.AC, sample=None, now_ms=8000),
            ModelProfileKind.UNAVAILABLE,
        )

        # I5: If start() raises after stop(), manager must NOT report stale 'running' state
        class _FailOnSecondStartLauncher(_FakeLauncher):
            def start(self, spec: object) -> int:
                if self.gen >= 1:
                    raise RuntimeError("spawn failed")
                return super().start(spec)

        fail_mgr = ServerManager(
            settings=settings,
            manifest=manifest,
            launcher=_FailOnSecondStartLauncher(),
            cooldown_ms=0,
        )
        fail_mgr.ensure_profile(power=PowerKind.AC, sample=rich_sample, now_ms=1000, port=8081)
        with self.assertRaises(RuntimeError):
            fail_mgr.ensure_profile(power=PowerKind.BATTERY, sample=fresh_sample, now_ms=7000, port=8082)
        self.assertIs(fail_mgr.active_profile, ModelProfileKind.UNAVAILABLE)
        self.assertEqual(fail_mgr.state, "stopped")


class ConformalZoomGateTests(unittest.TestCase):
    def test_conformal_gate_accepts_refines_once_and_abstains_on_overlap(self) -> None:
        scaler = TemperatureScaler(temperature=1.2)
        self.assertGreater(scaler.scale_logprobs([-0.02, -0.03]), 0.9)

        gate = SplitConformalZoomGate(scaler=scaler)
        threshold = gate.fit([0.05, 0.08, 0.10, 0.12, 0.15, 0.20], alpha=0.1)
        self.assertGreater(threshold, 0.0)

        # High confidence -> ACCEPT
        d_ok = gate.decide(
            token_logprobs=[-0.01, -0.02],
            already_refined=False,
            vision_enabled=True,
        )
        self.assertIs(d_ok.action, ConformalAction.ACCEPT)

        # Uncertain + vision + not yet refined -> ZOOM_REFINE (at most 1 crop)
        d_zoom = gate.decide(
            token_logprobs=[-1.5, -1.2],
            already_refined=False,
            vision_enabled=True,
        )
        self.assertIs(d_zoom.action, ConformalAction.ZOOM_REFINE)

        # Uncertain after 1 crop -> ABSTAIN_ASK (never a second crop)
        d_abstain = gate.decide(
            token_logprobs=[-1.5, -1.2],
            already_refined=True,
            vision_enabled=True,
        )
        self.assertIs(d_abstain.action, ConformalAction.ABSTAIN_ASK)

        # Nearby destructive overlap ALWAYS abstains even at high confidence
        d_overlap = gate.decide(
            token_logprobs=[-0.01, -0.01],
            already_refined=False,
            vision_enabled=True,
            nearby_destructive_overlap=True,
        )
        self.assertIs(d_overlap.action, ConformalAction.ABSTAIN_ASK)
