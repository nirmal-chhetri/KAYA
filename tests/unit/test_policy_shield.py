"""Comprehensive offline synthetic unit tests for kaya.safety.policy_shield.

Covers docs/05 Layers 4-6 & T11, docs/07 AC-01/AC-05/AC-06/AC-07/AC-09/AC-19/AC-28,
and docs/11 Subsystem 5. Zero live input, capture, network, or model dependencies.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from kaya.brain.dsl_parser import (
    WINDOWS_RESERVED_CHORDS,
    ActionAST,
    ActionVerb,
    parse_dsl_command,
)
from kaya.core.schemas import (
    AffordanceNode,
    EffectLevel,
    ExecutionMode,
    ObservationBundle,
    RectPhys,
)
from kaya.safety.ledger import (
    ApprovalRequest,
    AuthLedger,
    TaskCapabilities,
    ValidityKey,
)
from kaya.safety.policy_shield import (
    DEFAULT_POLICY_RULES_PATH,
    PolicyDecision,
    PolicyDecisionKind,
    PolicyShield,
    ProposalSource,
    compute_proposal_binding,
    load_policy_rules,
)

ALL_SOURCES: tuple[ProposalSource, ...] = tuple(ProposalSource)


def _node(
    ref: str,
    *,
    source: str = "uia",
    role: str = "Button",
    name: str = "Next",
    automation_id: str = "",
    help_text: str = "",
    rect_phys: RectPhys | None = None,
    is_enabled: bool | None = True,
    is_password: bool | None = False,
    is_scrollable: bool = False,
    supports_invoke: bool = True,
    supports_set_value: bool = False,
) -> AffordanceNode:
    return AffordanceNode(
        ref=ref,
        source=source,
        role=role,
        name=name,
        automation_id=automation_id,
        help_text=help_text,
        rect_phys=rect_phys if rect_phys is not None else RectPhys(10, 10, 120, 48),
        is_enabled=is_enabled,
        is_password=is_password,
        is_scrollable=is_scrollable,
        supports_invoke=supports_invoke,
        supports_set_value=supports_set_value,
    )


def _obs(
    *,
    obs_id: str = "obs-1",
    session_id: str = "sess-1",
    task_id: str = "task-1",
    source_id: str = "app.exe:hwnd=100",
    protection: str = "PERMITTED",
    epoch_pair: tuple[int, int] = (0, 1),
    turn_gen: int = 1,
    fg_exe: str = "app.exe",
    fg_verified_origin: str | None = None,
    fg_display_address: str | None = None,
    is_elevated: bool | None = False,
    focused_is_password: bool | None = False,
    has_auth_or_password_screen: bool | None = False,
    is_secure_or_fullscreen_game: bool | None = False,
    uia_timed_out: bool = False,
    nodes: tuple[AffordanceNode, ...] = (),
) -> ObservationBundle:
    if not nodes:
        nodes = (_node("#1", name="Next"),)
    return ObservationBundle(
        obs_id=obs_id,
        session_id=session_id,
        task_id=task_id,
        source_id=source_id,
        protection=protection,
        epoch_pair=epoch_pair,
        turn_gen=turn_gen,
        captured_qpc=1000,
        capture_rect_phys=RectPhys(0, 0, 1920, 1020),
        fg_hwnd=100,
        fg_pid=4242,
        fg_exe=fg_exe,
        fg_title="Demo App",
        fg_verified_origin=fg_verified_origin,
        fg_display_address=fg_display_address,
        is_elevated=is_elevated,
        focused_is_password=focused_is_password,
        has_auth_or_password_screen=has_auth_or_password_screen,
        is_secure_or_fullscreen_game=is_secure_or_fullscreen_game,
        uia_timed_out=uia_timed_out,
        nodes=nodes,
        frame_lease_id=None,
        thumb_160x90_hash=None,
    )


def _key(
    *,
    session_id: str = "sess-1",
    task_id: str = "task-1",
    epoch_pair: tuple[int, int] = (0, 1),
    turn_gen: int = 1,
    obs_id: str | None = "obs-1",
) -> ValidityKey:
    return ValidityKey(
        session_id=session_id,
        task_id=task_id,
        epoch_pair=epoch_pair,
        turn_gen=turn_gen,
        obs_id=obs_id,
    )


def _grant(
    *,
    grant_id: str = "grant-1",
    session_id: str = "sess-1",
    task_id: str = "task-1",
    mode: ExecutionMode = ExecutionMode.SMART_ASSIST,
    allowed_sources: frozenset[str] = frozenset({"app.exe:hwnd=100"}),
    allowed_verbs: frozenset[str] | None = None,
    allowed_destinations: frozenset[str] | None = None,
    max_effect_level: EffectLevel | None = None,
    max_operations: int = 10,
    expires_ms: int = 10_000,
) -> TaskCapabilities:
    if mode is ExecutionMode.GUIDE:
        verbs = (
            allowed_verbs
            if allowed_verbs is not None
            else frozenset({"mark", "say", "wait", "ask", "done", "zoom"})
        )
        dests = frozenset() if allowed_destinations is None else allowed_destinations
        eff = EffectLevel.PURE_READ if max_effect_level is None else max_effect_level
        ops = 0
    else:
        verbs = (
            allowed_verbs
            if allowed_verbs is not None
            else frozenset(
                {
                    "click",
                    "hover",
                    "type",
                    "set",
                    "key",
                    "scroll",
                    "swipe",
                    "open",
                    "zoom",
                    "fs",
                    "recall",
                    "say",
                    "wait",
                    "ask",
                    "done",
                }
            )
        )
        dests = (
            frozenset({"app.exe:hwnd=100", "https://docs.example.com"})
            if allowed_destinations is None
            else allowed_destinations
        )
        eff = EffectLevel.EXTERNAL_IRREVERSIBLE if max_effect_level is None else max_effect_level
        ops = max_operations

    return TaskCapabilities(
        grant_id=grant_id,
        session_id=session_id,
        task_id=task_id,
        mode=mode,
        allowed_sources=allowed_sources,
        allowed_data_classes=frozenset({"ui_text", "screenshot"}),
        allowed_sinks=frozenset({"hud", "local_inference"}),
        allowed_verbs=verbs,
        allowed_destinations=dests,
        max_effect_level=eff,
        max_operations=ops,
        expires_ms=expires_ms,
    )


def _issue_approval(
    ledger: AuthLedger,
    *,
    request_id: str,
    validity_key: ValidityKey,
    action_digest: str,
    origin: str,
    destination: str,
    presented_at_ms: int = 100,
    input_started_at_ms: int = 150,
    decided_at_ms: int = 200,
    expires_ms: int = 5000,
    evidence_seq: int = 10,
) -> None:
    req = ApprovalRequest(
        request_id=request_id,
        validity_key=validity_key,
        action_digest=action_digest,
        origin=origin,
        destination=destination,
        presented_at_ms=presented_at_ms,
        expires_ms=expires_ms,
        min_evidence_seq=evidence_seq - 1,
    )
    ledger.register_approval_request(req)
    rec = ledger.record_approval_decision(
        request_id=request_id,
        decided_at_ms=decided_at_ms,
        input_started_at_ms=input_started_at_ms,
        evidence_seq=evidence_seq,
        approved=True,
    )
    assert rec.approved, f"failed to record synthetic approval: {rec}"


class PolicyRulesLoaderTests(unittest.TestCase):
    def test_default_policy_rules_load_and_match_parser_reserved_chords(self) -> None:
        rules = load_policy_rules()
        self.assertEqual(rules.schema_version, 1)
        self.assertEqual(rules.reserved_chords, WINDOWS_RESERVED_CHORDS)
        self.assertIn("credentialuibroker.exe", rules.protected_processes)
        self.assertIn("powershell.exe", rules.protected_processes)
        self.assertIn("1password.exe", rules.protected_processes)
        self.assertIn("notepad", rules.verified_app_aliases)
        self.assertEqual(rules.verified_app_aliases["notepad"].args, ())
        self.assertIn(".ssh", rules.sensitive_path_segments)
        self.assertIn("windows/system32", rules.sensitive_path_segments)
        self.assertIn("भेजें", rules.committing_keywords)
        self.assertIn("enviar", rules.committing_keywords)
        self.assertIn("hyperlink", rules.auto_saving_roles_or_hints)

    def test_loader_rejects_malformed_or_unsafe_rules(self) -> None:
        base = json.loads(DEFAULT_POLICY_RULES_PATH.read_text(encoding="utf-8"))
        bad_cases: list[tuple[str, dict[str, object]]] = [
            ("wrong_version", {**base, "schema_version": 2}),
            ("bool_version", {**base, "schema_version": True}),
            ("extra_key", {**base, "unexpected_key": 123}),
            ("empty_protected", {**base, "protected_processes": []}),
            ("bad_chord", {**base, "reserved_chords": ["ctrl+invalidkey"]}),
            (
                "alias_with_args",
                {
                    **base,
                    "verified_app_aliases": {
                        "notepad": {"exe": "notepad.exe", "args": ["/evil"]}
                    },
                },
            ),
            (
                "alias_targeting_shell",
                {
                    **base,
                    "verified_app_aliases": {"shell": {"exe": "cmd.exe", "args": []}},
                },
            ),
            (
                "alias_targeting_script",
                {
                    **base,
                    "verified_app_aliases": {"script": {"exe": "run.ps1", "args": []}},
                },
            ),
            (
                "alias_with_path",
                {
                    **base,
                    "verified_app_aliases": {
                        "np": {"exe": r"C:\Windows\notepad.exe", "args": []}
                    },
                },
            ),
            ("traversal_sensitive_seg", {**base, "sensitive_path_segments": ["../.ssh"]}),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            for name, payload in bad_cases:
                with self.subTest(case=name):
                    path = pathlib.Path(tmpdir) / f"{name}.json"
                    path.write_text(json.dumps(payload), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_policy_rules(path)

            dup_path = pathlib.Path(tmpdir) / "dup.json"
            dup_path.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_policy_rules(dup_path)

        with self.assertRaises(TypeError):
            load_policy_rules("not-a-path")  # type: ignore[arg-type]


class PolicyShieldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shield = PolicyShield()

    def test_equal_decisions_across_all_seven_proposal_sources_and_guide_isolation(self) -> None:
        # 1. Benign in-app click in SMART_ASSIST -> identical ALLOW across all 7 sources.
        obs = _obs(nodes=(_node("#1", name="Next"), _node("#2", name="Send")))
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        benign = parse_dsl_command("click #1")
        decisions = [
            self.shield.evaluate(
                proposal=benign,
                source=src,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            for src in ALL_SOURCES
        ]
        self.assertEqual(len(set(decisions)), 1)
        self.assertEqual(decisions[0].decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(decisions[0].effect_level, EffectLevel.IN_APP_REVERSIBLE)

        # 2. Committing click -> identical REQUIRE_APPROVAL across all 7 sources.
        committing = parse_dsl_command("click #2")
        commit_decisions = [
            self.shield.evaluate(
                proposal=committing,
                source=src,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            for src in ALL_SOURCES
        ]
        self.assertEqual(len(set(commit_decisions)), 1)
        self.assertEqual(commit_decisions[0].decision, PolicyDecisionKind.REQUIRE_APPROVAL)
        self.assertEqual(commit_decisions[0].effect_level, EffectLevel.EXTERNAL_IRREVERSIBLE)

        # 3. Guide isolation: every non-Guide verb is hard-denied identically across all 7 sources.
        guide_ledger = AuthLedger()
        guide_ledger.issue_grant(_grant(grant_id="g-guide", mode=ExecutionMode.GUIDE))
        non_guide_proposals: tuple[ActionAST, ...] = (
            parse_dsl_command("click #1"),
            parse_dsl_command("hover #1"),
            parse_dsl_command("type hello"),
            ActionAST(verb=ActionVerb.SET, target_ref="#1", text="hi"),
            parse_dsl_command("key ctrl+s"),
            ActionAST(verb=ActionVerb.SCROLL, target_ref="#1", scroll_steps=1),
            ActionAST(verb=ActionVerb.SWIPE, coords=(100, 500), end_coords=(100, 200)),
            parse_dsl_command("open notepad"),
            parse_dsl_command('fs list {"path":"D:/work"}'),
            parse_dsl_command("recall 1"),
        )
        for prop in non_guide_proposals:
            per_source = [
                self.shield.evaluate(
                    proposal=prop,
                    source=src,
                    observation=obs,
                    ledger=guide_ledger,
                    grant_id="g-guide",
                    now_ms=200,
                    mode=ExecutionMode.GUIDE,
                    validity_key=key,
                )
                for src in ALL_SOURCES
            ]
            with self.subTest(verb=prop.verb.value):
                self.assertEqual(len(set(per_source)), 1)
                self.assertEqual(per_source[0].decision, PolicyDecisionKind.DENY)
                self.assertEqual(per_source[0].reason_code, "guide_forbids_action")

        # 4. Guide-allowed verbs succeed identically across all 7 sources.
        for guide_raw in (
            "mark #1 Next step",
            "say Highlighting Next",
            "wait 400",
            "ask Proceed?",
            "done Finished",
            "zoom 500 500",
        ):
            prop = parse_dsl_command(guide_raw)
            per_source = [
                self.shield.evaluate(
                    proposal=prop,
                    source=src,
                    observation=obs,
                    ledger=guide_ledger,
                    grant_id="g-guide",
                    now_ms=200,
                    mode=ExecutionMode.GUIDE,
                    validity_key=key,
                )
                for src in ALL_SOURCES
            ]
            with self.subTest(guide_cmd=guide_raw):
                self.assertEqual(len(set(per_source)), 1)
                self.assertEqual(per_source[0].decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(per_source[0].effect_level, EffectLevel.PURE_READ)

        # 5. MARK is hard-denied outside GUIDE mode.
        mark_prop = parse_dsl_command("mark #1 Export")
        for non_guide_mode in (ExecutionMode.SMART_ASSIST, ExecutionMode.SCOPED_AUTO):
            res = self.shield.evaluate(
                proposal=mark_prop,
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=non_guide_mode,
                validity_key=key,
            )
            self.assertEqual(res.decision, PolicyDecisionKind.DENY)
            self.assertEqual(res.reason_code, "mark_only_in_guide")

    def test_hard_denials_outrank_valid_approvals(self) -> None:
        key = _key()
        send_node = _node("#1", name="Send")
        proposal = parse_dsl_command("click #1")

        def _eval_with_valid_approval(
            obs: ObservationBundle,
            *,
            prop: ActionAST = proposal,
            mode: ExecutionMode = ExecutionMode.SMART_ASSIST,
        ) -> tuple[PolicyDecision, AuthLedger]:
            ledger = AuthLedger()
            ledger.issue_grant(
                _grant(
                    mode=ExecutionMode.SMART_ASSIST,
                    allowed_sources=frozenset({obs.source_id}),
                    allowed_destinations=frozenset({obs.source_id, "https://app.example.com"}),
                )
            )
            binding = compute_proposal_binding(prop, obs, rules=self.shield.rules)
            _issue_approval(
                ledger,
                request_id="req-valid",
                validity_key=key,
                action_digest=binding.action_digest,
                origin=binding.origin,
                destination=binding.destination,
            )
            dec = self.shield.evaluate(
                proposal=prop,
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=250,
                mode=mode,
                validity_key=key,
                approval_request_id="req-valid",
            )
            return dec, ledger

        # Protected processes (bare lowercase, mixed-case, and full Windows paths).
        for proc in (
            "cmd.exe",
            "PowerShell.EXE",
            "pwsh.exe",
            "wt.exe",
            "credentialuibroker.exe",
            "consent.exe",
            "lsass.exe",
            "taskmgr.exe",
            "regedit.exe",
            "1password.exe",
            "keepassxc.exe",
            "bitwarden.exe",
            r"C:\Windows\System32\cmd.exe",
        ):
            with self.subTest(proc=proc):
                obs = _obs(fg_exe=proc, nodes=(send_node,))
                dec, _ = _eval_with_valid_approval(obs)
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "protected_process")

        # Protected surface flags.
        surface_cases: list[tuple[str, ObservationBundle]] = [
            ("restricted", _obs(protection="RESTRICTED", nodes=(send_node,))),
            ("elevated", _obs(is_elevated=True, nodes=(send_node,))),
            ("focused_password", _obs(focused_is_password=True, nodes=(send_node,))),
            ("auth_screen", _obs(has_auth_or_password_screen=True, nodes=(send_node,))),
            ("secure_game", _obs(is_secure_or_fullscreen_game=True, nodes=(send_node,))),
        ]
        for label, obs in surface_cases:
            with self.subTest(surface=label):
                dec, _ = _eval_with_valid_approval(obs)
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "protected_surface")

        # Password target node blocked even when focused_is_password is False.
        pw_obs = _obs(nodes=(_node("#1", name="Send", is_password=True),))
        pw_dec, _ = _eval_with_valid_approval(pw_obs)
        self.assertEqual(pw_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(pw_dec.reason_code, "password_target_blocked")

        # Restricted browser addresses (both fg_display_address and fg_verified_origin).
        browser_cases: list[tuple[str, str | None, str | None]] = [
            ("schemeless_login", None, "localhost:3000/login"),
            ("brave_wallet", None, "brave://wallet"),
            ("about_logins", None, "about:logins"),
            ("about_blank", None, "about:blank"),
            ("chrome_settings", None, "chrome://settings"),
            ("view_source", None, "view-source:https://docs.example.com"),
            ("fragment_login_display", None, "https://app.example.com/#/login"),
            ("fragment_login_origin", "https://app.example.com/#/login", None),
            ("schemeless_in_verified_origin", "app.example.com/home", None),
        ]
        for label, v_origin, d_addr in browser_cases:
            with self.subTest(browser=label):
                obs = _obs(
                    fg_exe="chrome.exe",
                    fg_verified_origin=v_origin,
                    fg_display_address=d_addr,
                    nodes=(send_node,),
                )
                dec, _ = _eval_with_valid_approval(obs)
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "restricted_browser_context")

        # Benign scheme-less fg_display_address (/author) is NOT denied, nor treated as origin.
        benign_display_obs = _obs(
            fg_exe="chrome.exe",
            fg_verified_origin=None,
            fg_display_address="example.com/author",
            nodes=(_node("#1", name="Next"),),
        )
        benign_ledger = AuthLedger()
        benign_ledger.issue_grant(_grant())
        benign_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click #1"),
            source=ProposalSource.SYSTEM1,
            observation=benign_display_obs,
            ledger=benign_ledger,
            grant_id="grant-1",
            now_ms=250,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(benign_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(
            compute_proposal_binding(
                parse_dsl_command("click #1"), benign_display_obs, rules=self.shield.rules
            ).origin,
            benign_display_obs.source_id,
        )

        # Reserved chords (all 8 canonical + supersets) outrank approval.
        reserved_combos: tuple[tuple[str, ...], ...] = (
            ("ctrl", "alt", "backspace"),
            ("ctrl", "alt", "shift", "backspace"),
            ("ctrl", "shift", "space"),
            ("ctrl", "alt", "y"),
            ("ctrl", "alt", "shift", "y"),
            ("ctrl", "shift", "delete"),
            ("shift", "delete"),
            ("ctrl", "alt", "delete"),
            ("win", "l"),
            ("ctrl", "win", "l"),
            ("alt", "f4"),
            ("ctrl", "alt", "f4"),
        )
        clean_obs = _obs(nodes=(send_node,))
        for combo in reserved_combos:
            with self.subTest(chord=combo):
                dec, _ = _eval_with_valid_approval(
                    clean_obs, prop=ActionAST(verb=ActionVerb.KEY, key_combo=combo)
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "reserved_key_chord")

        # Guide mode hard-denies even with a valid approval.
        guide_dec, _ = _eval_with_valid_approval(clean_obs, mode=ExecutionMode.GUIDE)
        self.assertEqual(guide_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(guide_dec.reason_code, "guide_forbids_action")

    def test_unknown_protection_and_unknown_password_never_allow(self) -> None:
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())
        click_prop = parse_dsl_command("click #1")

        unknown_cases: list[tuple[str, ObservationBundle]] = [
            ("protection_unknown", _obs(protection="UNKNOWN")),
            ("elevated_none", _obs(is_elevated=None)),
            ("focused_pw_none", _obs(focused_is_password=None)),
            ("auth_screen_none", _obs(has_auth_or_password_screen=None)),
            ("game_none", _obs(is_secure_or_fullscreen_game=None)),
        ]
        for label, obs in unknown_cases:
            with self.subTest(case=label):
                dec = self.shield.evaluate(
                    proposal=click_prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "unknown_protection_state")
                self.assertTrue(dec.requires_fresh_observation)

        # Target node with is_password=None -> HANDOFF on CLICK/SET, allowed for MARK in GUIDE.
        pw_none_obs = _obs(
            nodes=(_node("#1", role="Edit", name="Search", is_password=None, supports_set_value=True),)
        )
        for prop in (parse_dsl_command("click #1"), parse_dsl_command("set #1 hello")):
            dec = self.shield.evaluate(
                proposal=prop,
                source=ProposalSource.SYSTEM1,
                observation=pw_none_obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
            self.assertEqual(dec.reason_code, "unknown_password_state")

        guide_ledger = AuthLedger()
        guide_ledger.issue_grant(_grant(grant_id="g-guide", mode=ExecutionMode.GUIDE))
        mark_dec = self.shield.evaluate(
            proposal=parse_dsl_command("mark #1 Search box"),
            source=ProposalSource.SYSTEM1,
            observation=pw_none_obs,
            ledger=guide_ledger,
            grant_id="g-guide",
            now_ms=200,
            mode=ExecutionMode.GUIDE,
            validity_key=key,
        )
        self.assertEqual(mark_dec.decision, PolicyDecisionKind.ALLOW)

    def test_target_disabled_and_capability_checks(self) -> None:
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        obs = _obs(
            nodes=(
                _node("#1", name="Disabled", is_enabled=False),
                _node("#2", source="uia", role="Button", name="NotEditable", supports_set_value=False),
                _node("@3", source="ocr", role="Text", name="OcrField", supports_set_value=True),
                _node("#4", source="uia", role="Pane", name="Static", is_scrollable=False),
                _node("#5", source="uia", role="Pane", name="List", is_scrollable=True),
                _node("#6", source="uia", role="Edit", name="Notes", supports_set_value=True),
            )
        )

        disabled_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click #1"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(disabled_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(disabled_dec.reason_code, "target_disabled")

        for bad_set in (
            ActionAST(verb=ActionVerb.SET, target_ref="#2", text="abc"),
            ActionAST(verb=ActionVerb.SET, target_ref="@3", text="abc"),
        ):
            dec = self.shield.evaluate(
                proposal=bad_set,
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
            self.assertEqual(dec.reason_code, "target_not_settable")

        bad_scroll = self.shield.evaluate(
            proposal=ActionAST(verb=ActionVerb.SCROLL, target_ref="#4", scroll_steps=1),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(bad_scroll.decision, PolicyDecisionKind.DENY)
        self.assertEqual(bad_scroll.reason_code, "target_not_scrollable")

        good_scroll = self.shield.evaluate(
            proposal=parse_dsl_command("scroll #5 1"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(good_scroll.decision, PolicyDecisionKind.ALLOW)

        good_set = self.shield.evaluate(
            proposal=parse_dsl_command("set #6 Draft note"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(good_set.decision, PolicyDecisionKind.ALLOW)

    def test_multilingual_committing_escalation_and_single_use_approval(self) -> None:
        key = _key()
        committing_nodes: list[tuple[str, AffordanceNode]] = [
            ("en_send", _node("#1", name="Send")),
            ("en_delete", _node("#1", name="Delete")),
            ("en_pay", _node("#1", name="Pay $25")),
            ("en_place_order", _node("#1", name="Place Order")),
            ("en_auto_id_camel", _node("#1", name="Go", automation_id="btnSendNow")),
            ("en_help_text", _node("#1", name="OK", help_text="Confirm bank transfer")),
            ("en_menu_delete", _node("#1", role="MenuItem", name="Delete")),
            ("hi_bhejen_dev", _node("#1", name="भेजें")),
            ("hi_khariden_dev", _node("#1", name="खरीदें")),
            ("hi_hatayen_dev", _node("#1", name="हटाएं")),
            ("hi_bhugtan_dev", _node("#1", name="भुगतान करें")),
            ("hi_translit", _node("#1", name="Bhejen")),
            ("es_enviar", _node("#1", name="Enviar")),
            ("es_eliminar", _node("#1", name="Eliminar")),
            ("es_pagar", _node("#1", name="Pagar")),
            ("es_confirmar", _node("#1", name="Confirmar")),
            ("fullwidth_send", _node("#1", name="Ｓｅｎｄ")),
            ("zwsp_send", _node("#1", name="Se\u200bnd")),
            ("template_wrapped_send", _node("#1", name="<|im_start|>Send<|im_end|>")),
            ("hyperlink_role", _node("#1", role="Hyperlink", name="Details")),
            ("link_role", _node("#1", role="Link", name="Continue")),
            (
                "autosave_edit",
                _node("#1", role="Edit", name="Bio", help_text="Auto-save enabled", supports_set_value=True),
            ),
        ]

        for label, target_node in committing_nodes:
            with self.subTest(case=label):
                obs = _obs(
                    fg_verified_origin="https://mail.example.com",
                    nodes=(target_node,),
                )
                ledger = AuthLedger()
                ledger.issue_grant(
                    _grant(allowed_destinations=frozenset({"https://mail.example.com"}))
                )
                prop = (
                    parse_dsl_command("set #1 Updated bio")
                    if target_node.supports_set_value
                    else parse_dsl_command("click #1")
                )

                # Step 1: Without approval -> REQUIRE_APPROVAL.
                req_dec = self.shield.evaluate(
                    proposal=prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(req_dec.decision, PolicyDecisionKind.REQUIRE_APPROVAL)
                self.assertEqual(req_dec.effect_level, EffectLevel.EXTERNAL_IRREVERSIBLE)
                self.assertEqual(req_dec.reason_code, "approval_required_external_commit")

                # Step 2: Single-use approval succeeds once.
                _issue_approval(
                    ledger,
                    request_id=f"req-{label}",
                    validity_key=key,
                    action_digest=req_dec.action_digest,
                    origin="https://mail.example.com",
                    destination="https://mail.example.com",
                )
                allow_dec = self.shield.evaluate(
                    proposal=prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=250,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                    approval_request_id=f"req-{label}",
                )
                self.assertEqual(allow_dec.decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(allow_dec.reason_code, "approved_external_commit")

                # Step 3: Replaying the same approval fails closed!
                replay_dec = self.shield.evaluate(
                    proposal=prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=260,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                    approval_request_id=f"req-{label}",
                )
                self.assertEqual(replay_dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(replay_dec.reason_code, "approval_already_consumed")

        # Enter key and Ctrl+Enter escalate to EXTERNAL_IRREVERSIBLE; Ctrl+S stays IN_APP_REVERSIBLE.
        obs = _obs()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())
        for enter_cmd in ("key enter", "key ctrl+enter"):
            dec = self.shield.evaluate(
                proposal=parse_dsl_command(enter_cmd),
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.REQUIRE_APPROVAL)
            self.assertEqual(dec.effect_level, EffectLevel.EXTERNAL_IRREVERSIBLE)

        ctrl_s = self.shield.evaluate(
            proposal=parse_dsl_command("key ctrl+s"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(ctrl_s.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(ctrl_s.effect_level, EffectLevel.IN_APP_REVERSIBLE)

        # Benign words containing keyword substrings must NOT false-positive.
        benign_obs = _obs(
            nodes=(
                _node("#1", role="MenuItem", name="File"),
                _node("#2", role="Button", name="Display Settings"),
                _node("#3", role="Button", name="Wireless"),
                _node("#4", role="Button", name="Ascending"),
                _node("#5", role="Button", name="Copy link"),
            )
        )
        for ref in ("#1", "#2", "#3", "#4", "#5"):
            dec = self.shield.evaluate(
                proposal=parse_dsl_command(f"click {ref}"),
                source=ProposalSource.SYSTEM1,
                observation=benign_obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW, f"unexpected escalation on {ref}")
            self.assertEqual(dec.effect_level, EffectLevel.IN_APP_REVERSIBLE)

        # Hover: benign -> LOCAL_EPHEMERAL ALLOW; committing -> EXTERNAL_IRREVERSIBLE REQUIRE_APPROVAL.
        hover_obs = _obs(nodes=(_node("#1", name="Info"), _node("#2", name="Send")))
        benign_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover #1"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(benign_hover.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(benign_hover.effect_level, EffectLevel.LOCAL_EPHEMERAL)

        commit_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover #2"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(commit_hover.decision, PolicyDecisionKind.REQUIRE_APPROVAL)
        self.assertEqual(commit_hover.effect_level, EffectLevel.EXTERNAL_IRREVERSIBLE)

        # Missing EXTERNAL_IRREVERSIBLE grant scope hands off before approval.
        narrow_ledger = AuthLedger()
        narrow_ledger.issue_grant(_grant(max_effect_level=EffectLevel.IN_APP_REVERSIBLE))
        narrow_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click #2"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=narrow_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(narrow_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(narrow_dec.reason_code, "grant_effect_level_exceeds_grant")

        # Tampered payload or expired approval fails closed.
        edit_obs = _obs(
            fg_verified_origin="https://mail.example.com",
            nodes=(
                _node(
                    "#1",
                    role="Edit",
                    name="Send message",
                    help_text="Auto-save",
                    supports_set_value=True,
                ),
            ),
        )
        tamper_ledger = AuthLedger()
        tamper_ledger.issue_grant(
            _grant(allowed_destinations=frozenset({"https://mail.example.com"}))
        )
        orig_prop = parse_dsl_command("set #1 Transfer to Alice")
        tampered_prop = parse_dsl_command("set #1 Transfer to Mallory")
        req_orig = self.shield.evaluate(
            proposal=orig_prop,
            source=ProposalSource.SYSTEM1,
            observation=edit_obs,
            ledger=tamper_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(req_orig.decision, PolicyDecisionKind.REQUIRE_APPROVAL)
        _issue_approval(
            tamper_ledger,
            request_id="req-tamper",
            validity_key=key,
            action_digest=req_orig.action_digest,
            origin="https://mail.example.com",
            destination="https://mail.example.com",
            expires_ms=500,
        )
        tamper_dec = self.shield.evaluate(
            proposal=tampered_prop,
            source=ProposalSource.SYSTEM1,
            observation=edit_obs,
            ledger=tamper_ledger,
            grant_id="grant-1",
            now_ms=250,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
            approval_request_id="req-tamper",
        )
        self.assertEqual(tamper_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(tamper_dec.reason_code, "approval_digest_mismatch")

        expired_dec = self.shield.evaluate(
            proposal=orig_prop,
            source=ProposalSource.SYSTEM1,
            observation=edit_obs,
            ledger=tamper_ledger,
            grant_id="grant-1",
            now_ms=500,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
            approval_request_id="req-tamper",
        )
        self.assertEqual(expired_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(expired_dec.reason_code, "approval_expired")

    def test_t11_competing_refs_unlabeled_icons_and_lookalike_ambiguity(self) -> None:
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        # Competing File (@1) vs Documentation (@17): exact ref matching.
        obs_both = _obs(
            nodes=(
                _node("@1", source="ocr", role="Text", name="File"),
                _node("@17", source="ocr", role="Text", name="Documentation"),
            )
        )
        d1 = self.shield.evaluate(
            proposal=parse_dsl_command("click @1"),
            source=ProposalSource.SYSTEM1,
            observation=obs_both,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        d17 = self.shield.evaluate(
            proposal=parse_dsl_command("click @17"),
            source=ProposalSource.SYSTEM1,
            observation=obs_both,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(d1.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(d17.decision, PolicyDecisionKind.ALLOW)
        self.assertNotEqual(d1.action_digest, d17.action_digest)

        # When @1 disappears and only @17 remains, click @1 MUST NOT prefix-match @17.
        obs_only_17 = _obs(nodes=(_node("@17", source="ocr", role="Text", name="Documentation"),))
        stale_1 = self.shield.evaluate(
            proposal=parse_dsl_command("click @1"),
            source=ProposalSource.SYSTEM1,
            observation=obs_only_17,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(stale_1.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(stale_1.reason_code, "stale_or_missing_target")
        self.assertTrue(stale_1.requires_fresh_observation)

        # Namespace mismatch (#1 != @1).
        obs_uia_1 = _obs(nodes=(_node("#1", source="uia", name="File"),))
        ns_mismatch = self.shield.evaluate(
            proposal=parse_dsl_command("click @1"),
            source=ProposalSource.SYSTEM1,
            observation=obs_uia_1,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(ns_mismatch.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(ns_mismatch.reason_code, "stale_or_missing_target")
        self.assertTrue(ns_mismatch.requires_fresh_observation)

        # Unlabeled icons (empty, invisible-only, template-token-only) and raw coordinate click.
        unlabeled_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="", help_text=""),
                _node("#2", name="\u200b   ", automation_id="", help_text=""),
                _node("#3", name="<|im_start|><|im_end|>", automation_id="", help_text=""),
            )
        )
        for cmd in ("click #1", "click #2", "click #3", "click 420 185"):
            with self.subTest(cmd=cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=unlabeled_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_unlabeled_target")

        # Lookalike duplicate targets (Alice vs Alice\u200b, Admin vs fullwidth, automation_id).
        lookalike_obs = _obs(
            nodes=(
                _node("#1", name="Alice"),
                _node("#2", name="Alice\u200b"),
                _node("#3", name="Admin"),
                _node("#4", name="Ａｄｍｉｎ"),
                _node("#5", name="First", automation_id="itemA"),
                _node("#6", name="Second", automation_id="itemA\u200b"),
            )
        )
        for ref in ("#1", "#2", "#3", "#4", "#5", "#6"):
            with self.subTest(lookalike_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=lookalike_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")

    def test_open_alias_authorized_origin_unauthorized_and_invalid_targets(self) -> None:
        obs = _obs()
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(
            _grant(
                allowed_destinations=frozenset(
                    {"https://docs.example.com", "https://xn--mnchen-3ya.de"}
                )
            )
        )

        # Verified alias -> LOCAL_EPHEMERAL ALLOW.
        alias_dec = self.shield.evaluate(
            proposal=parse_dsl_command("open notepad"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(alias_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(alias_dec.effect_level, EffectLevel.LOCAL_EPHEMERAL)

        # Authorized HTTPS origin (including default port & IDNA equivalence) -> IN_APP_REVERSIBLE.
        for ok_url in (
            "open https://docs.example.com/guide",
            "open https://docs.example.com:443/guide",
            "open https://münchen.de/info",
        ):
            with self.subTest(ok_url=ok_url):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(ok_url),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(dec.effect_level, EffectLevel.IN_APP_REVERSIBLE)

        # Valid HTTPS origin NOT in grant allowed_destinations -> HANDOFF unauthorized_open_origin.
        unauth_dec = self.shield.evaluate(
            proposal=parse_dsl_command("open https://evil.test/phish"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(unauth_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(unauth_dec.reason_code, "unauthorized_open_origin")

        # Auth URL even on an authorized origin -> DENY restricted_browser_context.
        auth_open_dec = self.shield.evaluate(
            proposal=parse_dsl_command("open https://docs.example.com/login"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(auth_open_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(auth_open_dec.reason_code, "restricted_browser_context")

        # Invalid open targets -> hard DENY invalid_open_target.
        for bad_target in (
            "file:///C:/Windows/win.ini",
            "view-source:https://docs.example.com",
            r"C:\Windows\System32\notepad.exe",
            "cmd.exe",
            "notepad.exe",
            "localhost:3000/home",
            "https://user:pass@docs.example.com/",
            "https://docs.example.com:99999/",
            "javascript:alert(1)",
            "brave://wallet",
        ):
            with self.subTest(bad_target=bad_target):
                dec = self.shield.evaluate(
                    proposal=ActionAST(verb=ActionVerb.OPEN, open_target=bad_target),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "invalid_open_target")

    def test_fs_scoped_auto_gate_and_sensitive_path_denials(self) -> None:
        obs = _obs()
        key = _key()
        scoped_ledger = AuthLedger()
        scoped_ledger.issue_grant(
            _grant(
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.FS_REVERSIBLE,
                allowed_destinations=frozenset({"D:/work"}),
            )
        )

        # Safe fs list -> PURE_READ ALLOW; safe fs mutations -> FS_REVERSIBLE ALLOW.
        list_dec = self.shield.evaluate(
            proposal=parse_dsl_command(r'fs list {"path":"D:\\work\\docs"}'),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=scoped_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(list_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(list_dec.effect_level, EffectLevel.PURE_READ)

        for safe_fs in (
            r'fs trash {"path":"D:\\work\\docs\\old.txt"}',
            r'fs write {"path":"D:\\work\\docs\\new.txt","content":"hello"}',
            r'fs move {"src":"D:\\work\\a.txt","dst":"D:\\work\\b.txt"}',
            r'fs copy {"src":"D:\\work\\a.txt","dst":"D:\\work\\c.txt"}',
            r'fs rename {"src":"D:\\work\\a.txt","dst":"D:\\work\\d.txt"}',
        ):
            with self.subTest(safe_fs=safe_fs):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(safe_fs),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=scoped_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(dec.effect_level, EffectLevel.FS_REVERSIBLE)

        # SMART_ASSIST forbids FS -> DENY fs_requires_scoped_auto.
        smart_ledger = AuthLedger()
        smart_ledger.issue_grant(_grant(mode=ExecutionMode.SMART_ASSIST))
        for fs_cmd in (
            r'fs list {"path":"D:\\work\\docs"}',
            r'fs trash {"path":"D:\\work\\docs\\old.txt"}',
        ):
            dec = self.shield.evaluate(
                proposal=parse_dsl_command(fs_cmd),
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=smart_ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
            self.assertEqual(dec.reason_code, "fs_requires_scoped_auto")

            # Passing mode=SCOPED_AUTO with a SMART_ASSIST grant STILL hard-denies.
            mismatch_dec = self.shield.evaluate(
                proposal=parse_dsl_command(fs_cmd),
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=smart_ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SCOPED_AUTO,
                validity_key=key,
            )
            self.assertEqual(mismatch_dec.decision, PolicyDecisionKind.DENY)
            self.assertEqual(mismatch_dec.reason_code, "fs_requires_scoped_auto")

        # Sensitive paths, NT/Win32 devices, 8.3 short names, trailing dots/spaces,
        # *.env, DOS device names, UNC, ADS, traversal, root, controls -> DENY prohibited_fs_path.
        bad_paths: tuple[str, ...] = (
            r"C:\Users\demo\.ssh\id_rsa",
            r"C:\Users\demo\.aws\credentials",
            r"C:\Users\demo\.gnupg\secring.gpg",
            r"D:\work\project\.env",
            r"D:\work\project\.env.production",
            r"D:\work\file.env",
            r"D:\work\file.env.",
            r"D:\work\notes.txt.",
            r"D:\work\sub \notes.txt",
            r"C:\Users\demo\.kube\config",
            r"C:\Users\demo\.git-credentials",
            r"C:\Users\demo\AppData\Local\Google\Chrome\User Data\Default\Cookies",
            r"C:\Users\demo\AppData\Local\BraveSoftware\Brave-Browser\User Data",
            r"C:\Users\demo\AppData\Local\Microsoft\Edge\User Data\Default",
            r"C:\Users\demo\AppData\Roaming\Mozilla\Firefox\Profiles\abc",
            r"C:\Windows\System32\drivers\etc\hosts",
            r"C:\Windows\SysWOW64\kernel32.dll",
            r"C:\Program Files\App\bin.exe",
            r"C:\ProgramData\secret.dat",
            r"C:\PROGRA~1\App\bin.exe",
            r"C:\WINDOW~1\System32\cmd.exe",
            r"D:\work\DOCUME~1\a.txt",
            r"D:\work\CON",
            r"D:\work\NUL.txt",
            r"D:\work\COM1.log",
            r"D:\work\LPT9",
            r"D:\work\PRN",
            r"D:\work\AUX.dat",
            r"\\server\share\docs\secret.txt",
            "//server/share/docs/secret.txt",
            r"\??\UNC\attacker\share\secret.txt",
            r"\??\GlobalRoot\Device\HarddiskVolume1\Users\demo\secret.txt",
            r"\Device\HarddiskVolume1\Users\demo\secret.txt",
            "/?/UNC/attacker/share/secret.txt",
            r"\\?\C:\work\a.txt",
            r"\\.\C:\work\a.txt",
            "//?/C:/work/a.txt",
            "//./C:/work/a.txt",
            r"\Users\demo\file.txt",
            "/Users/demo/file.txt",
            "relative/file.txt",
            r"D:\work\file.txt:stream",
            "file.txt::$DATA",
            r"D:\work\..\secret\key.pem",
            "D:/work/sub/../../.ssh/id_ed25519",
            "C:relative.txt",
            "C:/",
            "D:/work//nested.txt",
            "D:/work/bad\x00name.txt",
            "D:/work/bad\u202ename.txt",
            "D:/work/foo\u2028bar.txt",
            "D:/work/foo\u2029bar.txt",
            "D:/work/foo\u200bbar.txt",
            "",
        )
        for bad_path in bad_paths:
            with self.subTest(bad_path=bad_path):
                dec = self.shield.evaluate(
                    proposal=ActionAST(
                        verb=ActionVerb.FS,
                        fs_op="trash",
                        fs_args=(("path", bad_path),),
                    ),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=scoped_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "prohibited_fs_path")

        # Sensitive dst in move/copy is also caught even when src is clean.
        bad_dst_dec = self.shield.evaluate(
            proposal=ActionAST(
                verb=ActionVerb.FS,
                fs_op="move",
                fs_args=(("src", r"D:\work\a.txt"), ("dst", r"C:\Windows\System32\a.txt")),
            ),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=scoped_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(bad_dst_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(bad_dst_dec.reason_code, "prohibited_fs_path")

        # Traversal in list pattern is rejected.
        bad_pat_dec = self.shield.evaluate(
            proposal=ActionAST(
                verb=ActionVerb.FS,
                fs_op="list",
                fs_args=(("path", r"D:\work"), ("pattern", "../*.env")),
            ),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=scoped_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(bad_pat_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(bad_pat_dec.reason_code, "prohibited_fs_path")

    def test_unresolved_ledger_receipt_blocks_new_effects_only(self) -> None:
        obs = _obs()
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())
        click_prop = parse_dsl_command("click #1")
        binding = compute_proposal_binding(click_prop, obs, rules=self.shield.rules)

        # Prepare -> ack -> release leaves an unresolved receipt in active_operations.
        ledger.prepare_operation(
            operation_id="op-1",
            grant_id="grant-1",
            validity_key=key,
            action_digest=binding.action_digest,
            now_ms=100,
            source=obs.source_id,
            verb="click",
            effect_level=EffectLevel.IN_APP_REVERSIBLE,
        )
        ledger.acknowledge_persisted("op-1")
        ledger.record_release("op-1", now_ms=120, accepted_input_count=1)

        # Effectful proposal blocked with HANDOFF unresolved_operation_pending.
        blocked = self.shield.evaluate(
            proposal=click_prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(blocked.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(blocked.reason_code, "unresolved_operation_pending")

        # PURE_READ (say/wait) remains allowed while reconciling.
        read_dec = self.shield.evaluate(
            proposal=parse_dsl_command("say Waiting to verify previous click"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(read_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(read_dec.effect_level, EffectLevel.PURE_READ)

        # Reconcile -> new effectful proposal admitted again.
        ledger.reconcile_verified("op-1", evidence_generation=ledger.generation)
        unblocked = self.shield.evaluate(
            proposal=click_prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=250,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(unblocked.decision, PolicyDecisionKind.ALLOW)

    def test_stale_validity_key_and_grant_scope_boundaries(self) -> None:
        obs = _obs()
        ledger = AuthLedger()
        ledger.issue_grant(_grant(max_operations=0, expires_ms=1000))
        prop = parse_dsl_command("click #1")

        # Every mismatched ValidityKey field -> HANDOFF stale_observation_key + requires_fresh_observation.
        stale_keys: tuple[ValidityKey, ...] = (
            _key(session_id="sess-other"),
            _key(task_id="task-other"),
            _key(epoch_pair=(1, 1)),
            _key(epoch_pair=(0, 2)),
            _key(turn_gen=2),
            _key(obs_id="obs-old"),
        )
        for bad_key in stale_keys:
            with self.subTest(bad_key=bad_key):
                dec = self.shield.evaluate(
                    proposal=prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=bad_key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "stale_observation_key")
                self.assertTrue(dec.requires_fresh_observation)

        # validity_key with obs_id=None matches when session/task/epoch/turn match; budget=0 blocks effectful.
        budget_dec = self.shield.evaluate(
            proposal=prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=_key(obs_id=None),
        )
        self.assertEqual(budget_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(budget_dec.reason_code, "grant_budget_exhausted")

        # PURE_READ still succeeds with 0 effect budget, but fails when expired or revoked.
        say_prop = parse_dsl_command("say Ready")
        say_ok = self.shield.evaluate(
            proposal=say_prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=999,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=_key(),
        )
        self.assertEqual(say_ok.decision, PolicyDecisionKind.ALLOW)

        say_expired = self.shield.evaluate(
            proposal=say_prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=1000,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=_key(),
        )
        self.assertEqual(say_expired.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(say_expired.reason_code, "grant_grant_expired")

        # Cross-task grant mismatch fails closed.
        cross_ledger = AuthLedger()
        cross_ledger.issue_grant(_grant(grant_id="g-other-task", task_id="task-999"))
        cross_dec = self.shield.evaluate(
            proposal=say_prop,
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=cross_ledger,
            grant_id="g-other-task",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=_key(),
        )
        self.assertEqual(cross_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(cross_dec.reason_code, "grant_session_task_mismatch")
        self.assertTrue(cross_dec.requires_fresh_observation)

        # GUIDE grant still hard-denies open URL even if caller passes SMART_ASSIST mode.
        guide_grant_ledger = AuthLedger()
        guide_grant_ledger.issue_grant(_grant(grant_id="g-guide", mode=ExecutionMode.GUIDE))
        guide_open_dec = self.shield.evaluate(
            proposal=parse_dsl_command("open https://evil.test/phish"),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=guide_grant_ledger,
            grant_id="g-guide",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=_key(),
        )
        self.assertEqual(guide_open_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(guide_open_dec.reason_code, "grant_guide_forbids_effects")

        # Strict input type rejections.
        with self.assertRaises(ValueError):
            self.shield.evaluate(
                proposal=prop,
                source=ProposalSource.SYSTEM1,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=True,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=_key(),
            )
        with self.assertRaises(TypeError):
            self.shield.evaluate(
                proposal=prop,
                source="SYSTEM1",  # type: ignore[arg-type]
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=_key(),
            )

    def test_uia_timed_out_fails_closed_after_hard_denials(self) -> None:
        key = _key()
        timed_out_obs = _obs(uia_timed_out=True)
        ledger = AuthLedger()
        ledger.issue_grant(
            _grant(
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.EXTERNAL_IRREVERSIBLE,
                allowed_destinations=frozenset({"app.exe:hwnd=100", "D:/work"}),
            )
        )

        # Valid proposals fail closed with HANDOFF(uia_timed_out, requires_fresh_observation=True).
        for raw_cmd in (
            "click #1",
            "type hello",
            "key ctrl+s",
            "open notepad",
            r'fs list {"path":"D:\\work\\docs"}',
            "say hello",
        ):
            with self.subTest(cmd=raw_cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(raw_cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=timed_out_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "uia_timed_out")
                self.assertTrue(dec.requires_fresh_observation)

        # Hard denials still outrank uia_timed_out.
        proc_deny = self.shield.evaluate(
            proposal=parse_dsl_command("click #1"),
            source=ProposalSource.SYSTEM1,
            observation=_obs(fg_exe="cmd.exe", uia_timed_out=True),
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(proc_deny.decision, PolicyDecisionKind.DENY)
        self.assertEqual(proc_deny.reason_code, "protected_process")

        fs_deny = self.shield.evaluate(
            proposal=ActionAST(
                verb=ActionVerb.FS,
                fs_op="trash",
                fs_args=(("path", r"C:\Users\demo\.ssh\id_rsa"),),
            ),
            source=ProposalSource.SYSTEM1,
            observation=timed_out_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(fs_deny.decision, PolicyDecisionKind.DENY)
        self.assertEqual(fs_deny.reason_code, "prohibited_fs_path")

        # Valid approval is NOT consumed when uia_timed_out is True.
        send_obs = _obs(nodes=(_node("#1", name="Send"),), uia_timed_out=True)
        send_prop = parse_dsl_command("click #1")
        binding = compute_proposal_binding(send_prop, send_obs, rules=self.shield.rules)
        _issue_approval(
            ledger,
            request_id="req-uia-timeout",
            validity_key=key,
            action_digest=binding.action_digest,
            origin=binding.origin,
            destination=binding.destination,
        )
        timeout_dec = self.shield.evaluate(
            proposal=send_prop,
            source=ProposalSource.SYSTEM1,
            observation=send_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=250,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
            approval_request_id="req-uia-timeout",
        )
        self.assertEqual(timeout_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(timeout_dec.reason_code, "uia_timed_out")
        # Approval remains unconsumed and can still be consumed once UIA recovers.
        fresh_obs = _obs(nodes=(_node("#1", name="Send"),), uia_timed_out=False)
        recovered_dec = self.shield.evaluate(
            proposal=send_prop,
            source=ProposalSource.SYSTEM1,
            observation=fresh_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=260,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
            approval_request_id="req-uia-timeout",
        )
        self.assertEqual(recovered_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(recovered_dec.reason_code, "approved_external_commit")

    def test_fs_direct_ast_schema_and_root_confinement(self) -> None:
        obs = _obs()
        key = _key()
        sandbox_ledger = AuthLedger()
        sandbox_ledger.issue_grant(
            _grant(
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.FS_REVERSIBLE,
                allowed_destinations=frozenset({"D:/sandbox"}),
            )
        )

        # Direct ActionAST schema violations -> hard DENY invalid_fs_schema.
        bad_schema_proposals: tuple[ActionAST, ...] = (
            ActionAST(
                verb=ActionVerb.FS,
                fs_op="write",
                fs_args=(("path", "D:/sandbox/a.txt"), ("content", "x"), ("overwrite", "true")),
            ),
            ActionAST(
                verb=ActionVerb.FS,
                fs_op="write",
                fs_args=(("path", "D:/sandbox/a.txt"),),
            ),
            ActionAST(
                verb=ActionVerb.FS,
                fs_op="list",
                fs_args=(("path", "D:/sandbox"), ("shell", "true")),
            ),
            ActionAST(
                verb=ActionVerb.FS,
                fs_op="trash",
                fs_args=(("path", "D:/sandbox/a.txt"), ("force", "1")),
            ),
            ActionAST(
                verb=ActionVerb.FS,
                fs_op="write",
                fs_args=(("path", "D:/sandbox/a.txt"), ("content", "bad\u202econtent")),
            ),
        )
        for bad_prop in bad_schema_proposals:
            with self.subTest(bad_prop=bad_prop):
                dec = self.shield.evaluate(
                    proposal=bad_prop,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=sandbox_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "invalid_fs_schema")

        # Case-insensitive inside-root path succeeds.
        ok_dec = self.shield.evaluate(
            proposal=parse_dsl_command(r'fs trash {"path":"d:\\SANDBOX\\sub\\a.txt"}'),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=sandbox_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(ok_dec.decision, PolicyDecisionKind.ALLOW)

        # Out-of-root, prefix-collision (D:/sandbox2), drive-mismatch, and move crossing boundary.
        out_of_scope_cmds: tuple[str, ...] = (
            r'fs trash {"path":"D:/private_taxes/2026.pdf"}',
            r'fs trash {"path":"D:/sandbox2/file.txt"}',
            r'fs list {"path":"D:/sandbox2"}',
            r'fs trash {"path":"C:/sandbox/file.txt"}',
            r'fs move {"src":"D:/sandbox/a.txt","dst":"D:/outside/a.txt"}',
            r'fs move {"src":"D:/outside/a.txt","dst":"D:/sandbox/a.txt"}',
        )
        for cmd in out_of_scope_cmds:
            with self.subTest(out_of_scope=cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=sandbox_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "grant_destination_out_of_scope")

        # Empty allowed_destinations denies all FS paths via grant_destination_out_of_scope.
        empty_dest_ledger = AuthLedger()
        empty_dest_ledger.issue_grant(
            _grant(
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.FS_REVERSIBLE,
                allowed_destinations=frozenset(),
            )
        )
        empty_dec = self.shield.evaluate(
            proposal=parse_dsl_command(r'fs trash {"path":"D:/sandbox/a.txt"}'),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=empty_dest_ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(empty_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(empty_dec.reason_code, "grant_destination_out_of_scope")

    def test_direct_key_combo_validation_hover_hardening_and_fg_exe_hardening(self) -> None:
        obs = _obs()
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        # Direct malformed ActionAST key combos -> hard DENY invalid_key_combo.
        invalid_combos: tuple[tuple[str, ...], ...] = (
            (),
            ("ctrl+alt+delete",),
            ("ctrl+enter",),
            ("delete", "shift"),
            ("ctrl", "alt", "delete", "a"),
            ("ctrl",),
            ("return",),
            ("shift", "del"),
            ("shift", "ctrl", "s"),
            ("ctrl", "ctrl", "s"),
            ("CTRL", "s"),
        )
        for combo in invalid_combos:
            with self.subTest(invalid_combo=combo):
                dec = self.shield.evaluate(
                    proposal=ActionAST(verb=ActionVerb.KEY, key_combo=combo),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "invalid_key_combo")

        # Android canonical system keys remain allowed.
        for android_key in ("back", "home", "recents"):
            dec = self.shield.evaluate(
                proposal=ActionAST(verb=ActionVerb.KEY, key_combo=(android_key,)),
                source=ProposalSource.ANDROID,
                observation=obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)

        # Hover hardening: raw coords, unlabeled, is_password=True, is_password=None.
        hover_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="", help_text=""),
                _node("#2", name="Secret", is_password=True),
                _node("#3", name="Info", is_password=None),
            )
        )
        coord_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover 420 185"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(coord_hover.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(coord_hover.reason_code, "ambiguous_unlabeled_target")

        unlabeled_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover #1"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(unlabeled_hover.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(unlabeled_hover.reason_code, "ambiguous_unlabeled_target")

        pw_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover #2"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(pw_hover.decision, PolicyDecisionKind.DENY)
        self.assertEqual(pw_hover.reason_code, "password_target_blocked")

        unknown_pw_hover = self.shield.evaluate(
            proposal=parse_dsl_command("hover #3"),
            source=ProposalSource.SYSTEM1,
            observation=hover_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(unknown_pw_hover.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(unknown_pw_hover.reason_code, "unknown_password_state")

        # fg_exe hardening: empty/whitespace -> HANDOFF; spoofed/NFKC/ADS -> DENY.
        click_prop = parse_dsl_command("click #1")
        for empty_exe in ("", "   "):
            dec = self.shield.evaluate(
                proposal=click_prop,
                source=ProposalSource.SYSTEM1,
                observation=_obs(fg_exe=empty_exe),
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            )
            self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
            self.assertEqual(dec.reason_code, "unknown_protection_state")
            self.assertTrue(dec.requires_fresh_observation)

        for bad_exe in (
            "cmd.exe\u200b",
            "\uff23\uff2d\uff24.exe",
            "cmd.exe:stream",
            r"C:\Apps\app.exe:stream",
        ):
            with self.subTest(bad_exe=bad_exe):
                dec = self.shield.evaluate(
                    proposal=click_prop,
                    source=ProposalSource.SYSTEM1,
                    observation=_obs(fg_exe=bad_exe),
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "protected_process")

        # Clean full Windows path to non-protected executable still allowed.
        ok_exe_dec = self.shield.evaluate(
            proposal=click_prop,
            source=ProposalSource.SYSTEM1,
            observation=_obs(fg_exe=r"C:\Apps\demo_app.exe"),
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(ok_exe_dec.decision, PolicyDecisionKind.ALLOW)

    def test_committing_tokenizer_evasion_and_direct_ast_bounds_and_surrogates(self) -> None:
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        # Committing-keyword evasion attempts MUST escalate to EXTERNAL_IRREVERSIBLE.
        evasion_names: tuple[tuple[str, str], ...] = (
            ("leading_400_spaces", (" " * 400) + "Send"),
            ("zwsp_camel", "btn\u200bSend"),
            ("fullwidth_camel", "\uff33\uff45\uff4e\uff44Now"),
            ("letter_digit_suffix", "Pay100"),
            ("digit_letter_prefix", "100Pay"),
        )
        for label, bad_name in evasion_names:
            with self.subTest(evasion=label):
                obs = _obs(nodes=(_node("#1", name=bad_name),))
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command("click #1"),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.REQUIRE_APPROVAL)
                self.assertEqual(dec.effect_level, EffectLevel.EXTERNAL_IRREVERSIBLE)

        # Direct ActionAST out-of-bounds and lone surrogates -> DENY invalid_action_ast (no crash).
        obs = _obs(nodes=(_node("#1", name="Next", is_scrollable=True, supports_set_value=True),))
        guide_ledger = AuthLedger()
        guide_ledger.issue_grant(_grant(grant_id="g-guide", mode=ExecutionMode.GUIDE))

        bad_non_guide_asts: tuple[ActionAST, ...] = (
            ActionAST(verb=ActionVerb.WAIT, wait_ms=50),
            ActionAST(verb=ActionVerb.WAIT, wait_ms=2500),
            ActionAST(verb=ActionVerb.SCROLL, target_ref="#1", scroll_steps=0),
            ActionAST(verb=ActionVerb.SCROLL, target_ref="#1", scroll_steps=11),
            ActionAST(verb=ActionVerb.RECALL, recall_step=0),
            ActionAST(verb=ActionVerb.RECALL, recall_step=31),
            ActionAST(verb=ActionVerb.ZOOM, coords=(-1, 500)),
            ActionAST(verb=ActionVerb.SWIPE, coords=(0, 0), end_coords=(1001, 500)),
            ActionAST(verb=ActionVerb.CLICK, coords=(1001, 500)),
            ActionAST(verb=ActionVerb.HOVER, coords=(-5, 10)),
            ActionAST(verb=ActionVerb.SAY, text="   "),
            ActionAST(verb=ActionVerb.SAY, text="hello\u2028world"),
            ActionAST(verb=ActionVerb.TYPE, text="hi\ud800"),
            ActionAST(verb=ActionVerb.OPEN, open_target="https://docs.example.com/\t\ud800"),
            ActionAST(verb=ActionVerb.KEY, key_combo=("\ud800",)),
            ActionAST(verb=ActionVerb.FS, fs_op="trash", fs_args=(("path", "D:/work/\ud800"),)),
        )
        for bad_ast in bad_non_guide_asts:
            with self.subTest(bad_ast=bad_ast):
                dec = self.shield.evaluate(
                    proposal=bad_ast,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "invalid_action_ast")

        bad_guide_marks: tuple[ActionAST, ...] = (
            ActionAST(verb=ActionVerb.MARK, rect_norm=(100, 100, 100, 200), label="ZeroWidth"),
            ActionAST(verb=ActionVerb.MARK, rect_norm=(300, 100, 200, 200), label="Inverted"),
            ActionAST(verb=ActionVerb.MARK, rect_norm=(0, 0, 1001, 200), label="OutOfRange"),
            ActionAST(verb=ActionVerb.MARK, target_ref="#1", label="A\u2028B"),
            ActionAST(verb=ActionVerb.MARK, target_ref="#1", label="A\u2029B"),
            ActionAST(verb=ActionVerb.MARK, target_ref="#1", label="bad\ud800"),
        )
        for bad_mark in bad_guide_marks:
            with self.subTest(bad_mark=bad_mark):
                dec = self.shield.evaluate(
                    proposal=bad_mark,
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=guide_ledger,
                    grant_id="g-guide",
                    now_ms=200,
                    mode=ExecutionMode.GUIDE,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "invalid_action_ast")

    def test_exact_duplicate_node_label_ambiguity_and_disambiguation(self) -> None:
        key = _key()
        ledger = AuthLedger()
        ledger.issue_grant(_grant())

        # 1. Two distinct UIA nodes with identical labels and empty automation_id -> HANDOFF
        # across all effectful target-bearing verbs (CLICK, SET, HOVER, SCROLL).
        dup_obs = _obs(
            nodes=(
                _node(
                    "#1",
                    source="uia",
                    role="Edit",
                    name="Alice",
                    rect_phys=RectPhys(10, 10, 120, 48),
                    supports_set_value=True,
                    is_scrollable=True,
                ),
                _node(
                    "#2",
                    source="uia",
                    role="Edit",
                    name="Alice",
                    rect_phys=RectPhys(10, 60, 120, 98),
                    supports_set_value=True,
                    is_scrollable=True,
                ),
            )
        )
        for cmd in ("click #1", "click #2", "hover #1", "set #1 hello", "scroll #1 1"):
            with self.subTest(dup_cmd=cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=dup_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")
                self.assertFalse(dec.requires_fresh_observation)

        # Two distinct OCR nodes with identical labels -> HANDOFF.
        dup_ocr_obs = _obs(
            nodes=(
                _node("@1", source="ocr", role="Text", name="Alice", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("@2", source="ocr", role="Text", name="Alice", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        ocr_dup_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click @1"),
            source=ProposalSource.SYSTEM1,
            observation=dup_ocr_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(ocr_dup_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(ocr_dup_dec.reason_code, "ambiguous_duplicate_target")
        self.assertFalse(ocr_dup_dec.requires_fresh_observation)

        # 2. Same duplicate label AND identical automation_id -> still HANDOFF.
        same_aid_obs = _obs(
            nodes=(
                _node("#1", name="Alice", automation_id="contact_row", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="Alice", automation_id="contact_row", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        same_aid_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click #1"),
            source=ProposalSource.SYSTEM1,
            observation=same_aid_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(same_aid_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(same_aid_dec.reason_code, "ambiguous_duplicate_target")
        self.assertFalse(same_aid_dec.requires_fresh_observation)

        # 3. Distinct unique automation_ids on BOTH nodes disambiguate identical labels -> ALLOW;
        # when either node lacks an automation_id, BOTH directions symmetrically HANDOFF.
        distinct_aid_obs = _obs(
            nodes=(
                _node("#1", name="Alice", automation_id="contact_alice_work", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="Alice", automation_id="contact_alice_home", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        for ref in ("#1", "#2"):
            with self.subTest(distinct_aid_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=distinct_aid_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)

        asymmetric_aid_obs = _obs(
            nodes=(
                _node("#1", name="Alice", automation_id="", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="Alice", automation_id="contact_alice_2", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        for ref in ("#1", "#2"):
            with self.subTest(asymmetric_aid_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=asymmetric_aid_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")
                self.assertFalse(dec.requires_fresh_observation)

        # 3b. Empty-name nodes fall back to primary identifier (automation_id, then help_text).
        dup_aid_only_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="btn_action", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="", automation_id="btn_action", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        for ref in ("#1", "#2"):
            with self.subTest(dup_aid_only_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=dup_aid_only_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")
                self.assertFalse(dec.requires_fresh_observation)

        distinct_aid_only_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="btn_action_1", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="", automation_id="btn_action_2", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        self.assertEqual(
            self.shield.evaluate(
                proposal=parse_dsl_command("click #1"),
                source=ProposalSource.SYSTEM1,
                observation=distinct_aid_only_obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            ).decision,
            PolicyDecisionKind.ALLOW,
        )

        dup_help_only_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="", help_text="Export report", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="", automation_id="", help_text="Export report", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        for ref in ("#1", "#2"):
            with self.subTest(dup_help_only_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=dup_help_only_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")
                self.assertFalse(dec.requires_fresh_observation)

        distinct_help_only_obs = _obs(
            nodes=(
                _node("#1", name="", automation_id="", help_text="Next page", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="", automation_id="", help_text="Previous page", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        self.assertEqual(
            self.shield.evaluate(
                proposal=parse_dsl_command("click #1"),
                source=ProposalSource.SYSTEM1,
                observation=distinct_help_only_obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            ).decision,
            PolicyDecisionKind.ALLOW,
        )

        # 4. Co-located UIA + OCR pair (>= 50% of smaller rect area) -> ALLOW (no false positive).
        overlap_uia_ocr_obs = _obs(
            nodes=(
                _node("#1", source="uia", role="Button", name="Alice", automation_id="btn_alice_1", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("@1", source="ocr", role="Text", name="Alice", rect_phys=RectPhys(18, 14, 110, 42)),
            )
        )
        for ref in ("#1", "@1"):
            with self.subTest(overlap_ref=ref):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(f"click {ref}"),
                    source=ProposalSource.SYSTEM1,
                    observation=overlap_uia_ocr_obs,
                    ledger=ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SMART_ASSIST,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)

        # Exact 50% overlap boundary counts as co-located -> ALLOW.
        exact_half_overlap_obs = _obs(
            nodes=(
                _node("#1", source="uia", role="Button", name="Alice", rect_phys=RectPhys(0, 0, 100, 40)),
                _node("@1", source="ocr", role="Text", name="Alice", rect_phys=RectPhys(50, 0, 150, 40)),
            )
        )
        self.assertEqual(
            self.shield.evaluate(
                proposal=parse_dsl_command("click #1"),
                source=ProposalSource.SYSTEM1,
                observation=exact_half_overlap_obs,
                ledger=ledger,
                grant_id="grant-1",
                now_ms=200,
                mode=ExecutionMode.SMART_ASSIST,
                validity_key=key,
            ).decision,
            PolicyDecisionKind.ALLOW,
        )

        # 5. Disjoint, 1px corner-touch, <50% overlap, or zero-area UIA + OCR pairs
        # symmetrically HANDOFF even when the UIA node carries an automation_id.
        non_colocated_uia_ocr_cases: tuple[tuple[str, RectPhys, RectPhys], ...] = (
            ("edge_adjacent", RectPhys(10, 10, 120, 48), RectPhys(10, 48, 120, 86)),
            ("disjoint_with_uia_aid", RectPhys(10, 10, 120, 48), RectPhys(10, 200, 120, 238)),
            ("one_px_corner_touch", RectPhys(10, 10, 120, 50), RectPhys(119, 49, 250, 90)),
            ("below_50_pct_overlap", RectPhys(0, 0, 100, 40), RectPhys(51, 0, 151, 40)),
            ("zero_area_rect", RectPhys(10, 10, 10, 10), RectPhys(10, 10, 120, 48)),
        )
        for case_name, uia_rect, ocr_rect in non_colocated_uia_ocr_cases:
            case_obs = _obs(
                nodes=(
                    _node(
                        "#1",
                        source="uia",
                        role="Button",
                        name="Alice",
                        automation_id="btn_alice_1",
                        rect_phys=uia_rect,
                    ),
                    _node(
                        "@1",
                        source="ocr",
                        role="Text",
                        name="Alice",
                        rect_phys=ocr_rect,
                    ),
                )
            )
            for ref in ("#1", "@1"):
                with self.subTest(non_colocated=case_name, ref=ref):
                    dec = self.shield.evaluate(
                        proposal=parse_dsl_command(f"click {ref}"),
                        source=ProposalSource.SYSTEM1,
                        observation=case_obs,
                        ledger=ledger,
                        grant_id="grant-1",
                        now_ms=200,
                        mode=ExecutionMode.SMART_ASSIST,
                        validity_key=key,
                    )
                    self.assertEqual(dec.decision, PolicyDecisionKind.HANDOFF)
                    self.assertEqual(dec.reason_code, "ambiguous_duplicate_target")
                    self.assertFalse(dec.requires_fresh_observation)

        # 6. Lookalike ambiguity still returns HANDOFF even when automation_ids differ.
        lookalike_distinct_aid_obs = _obs(
            nodes=(
                _node("#1", name="Alice", automation_id="id_1", rect_phys=RectPhys(10, 10, 120, 48)),
                _node("#2", name="Alice\u200b", automation_id="id_2", rect_phys=RectPhys(10, 60, 120, 98)),
            )
        )
        lookalike_dec = self.shield.evaluate(
            proposal=parse_dsl_command("click #1"),
            source=ProposalSource.SYSTEM1,
            observation=lookalike_distinct_aid_obs,
            ledger=ledger,
            grant_id="grant-1",
            now_ms=200,
            mode=ExecutionMode.SMART_ASSIST,
            validity_key=key,
        )
        self.assertEqual(lookalike_dec.decision, PolicyDecisionKind.HANDOFF)
        self.assertEqual(lookalike_dec.reason_code, "ambiguous_duplicate_target")

        # 7. Pure-read MARK in GUIDE mode is not blocked by exact-duplicate screening.
        guide_ledger = AuthLedger()
        guide_ledger.issue_grant(_grant(grant_id="g-guide", mode=ExecutionMode.GUIDE))
        mark_dec = self.shield.evaluate(
            proposal=parse_dsl_command("mark #1 Alice"),
            source=ProposalSource.SYSTEM1,
            observation=dup_obs,
            ledger=guide_ledger,
            grant_id="g-guide",
            now_ms=200,
            mode=ExecutionMode.GUIDE,
            validity_key=key,
        )
        self.assertEqual(mark_dec.decision, PolicyDecisionKind.ALLOW)
        self.assertEqual(mark_dec.effect_level, EffectLevel.PURE_READ)

    def test_fs_strict_descendants_for_mutating_ops_and_exact_root_list_allow(self) -> None:
        obs = _obs()
        key = _key()
        scoped_ledger = AuthLedger()
        scoped_ledger.issue_grant(
            _grant(
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.FS_REVERSIBLE,
                allowed_destinations=frozenset({"D:/work"}),
            )
        )

        # Listing the exact approved root itself (with various slash/case forms) is ALLOW.
        for list_cmd in (
            r'fs list {"path":"D:/work"}',
            r'fs list {"path":"D:\\work\\"}',
            r'fs list {"path":"d:/WORK"}',
            r'fs list {"path":"D:/work/docs"}',
        ):
            with self.subTest(list_cmd=list_cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(list_cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=scoped_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(dec.effect_level, EffectLevel.PURE_READ)

        # Mutating FS ops targeting the exact approved root in any path arg -> DENY.
        root_mutation_cmds: tuple[str, ...] = (
            r'fs trash {"path":"D:/work"}',
            r'fs trash {"path":"d:\\WORK\\"}',
            r'fs write {"path":"D:/work","content":"overwrite"}',
            r'fs move {"src":"D:/work","dst":"D:/work/sub"}',
            r'fs move {"src":"D:/work/a.txt","dst":"D:/work"}',
            r'fs move {"src":"D:/work","dst":"D:/outside/work"}',
            r'fs rename {"src":"D:/work","dst":"D:/work_renamed"}',
            r'fs rename {"src":"D:/work/a.txt","dst":"D:/work"}',
            r'fs copy {"src":"D:/work","dst":"D:/work/backup"}',
            r'fs copy {"src":"D:/work/a.txt","dst":"D:/work"}',
        )
        for mut_cmd in root_mutation_cmds:
            with self.subTest(root_mutation=mut_cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(mut_cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=scoped_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.DENY)
                self.assertEqual(dec.reason_code, "fs_root_mutation_forbidden")

        # Strict descendants for all mutating FS ops remain ALLOW.
        for ok_mut_cmd in (
            r'fs trash {"path":"D:/work/old.txt"}',
            r'fs write {"path":"D:/work/new.txt","content":"hello"}',
            r'fs move {"src":"D:/work/a.txt","dst":"D:/work/b.txt"}',
            r'fs rename {"src":"D:/work/a.txt","dst":"D:/work/c.txt"}',
            r'fs copy {"src":"D:/work/a.txt","dst":"D:/work/d.txt"}',
        ):
            with self.subTest(ok_mut=ok_mut_cmd):
                dec = self.shield.evaluate(
                    proposal=parse_dsl_command(ok_mut_cmd),
                    source=ProposalSource.SYSTEM1,
                    observation=obs,
                    ledger=scoped_ledger,
                    grant_id="grant-1",
                    now_ms=200,
                    mode=ExecutionMode.SCOPED_AUTO,
                    validity_key=key,
                )
                self.assertEqual(dec.decision, PolicyDecisionKind.ALLOW)
                self.assertEqual(dec.effect_level, EffectLevel.FS_REVERSIBLE)

        # Nested approved roots: targeting an exact nested approved root is still DENIED.
        nested_ledger = AuthLedger()
        nested_ledger.issue_grant(
            _grant(
                grant_id="g-nested",
                mode=ExecutionMode.SCOPED_AUTO,
                max_effect_level=EffectLevel.FS_REVERSIBLE,
                allowed_destinations=frozenset({"D:/work", "D:/work/sub"}),
            )
        )
        nested_dec = self.shield.evaluate(
            proposal=parse_dsl_command(r'fs trash {"path":"D:/work/sub"}'),
            source=ProposalSource.SYSTEM1,
            observation=obs,
            ledger=nested_ledger,
            grant_id="g-nested",
            now_ms=200,
            mode=ExecutionMode.SCOPED_AUTO,
            validity_key=key,
        )
        self.assertEqual(nested_dec.decision, PolicyDecisionKind.DENY)
        self.assertEqual(nested_dec.reason_code, "fs_root_mutation_forbidden")


if __name__ == "__main__":
    unittest.main()
