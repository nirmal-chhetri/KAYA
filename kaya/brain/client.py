"""Pure local llama-server HTTP/1.1 protocol codecs and security validator (AC-16, AC-23, T8).

Stdlib-only plus kaya.config and kaya.brain.prompt_builder (no httpx/socket/http/urllib).
Network I/O lives in kaya/inference_adapter.py behind InferenceTransport.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from kaya.brain.prompt_builder import (
    SYS1_RESPONSE_RESERVE,
    SYS2_RESPONSE_RESERVE,
    BuiltPrompt,
)
from kaya.config import DEFAULT_LOOPBACK_HOST

MIN_EPHEMERAL_PORT: int = 1024
MAX_PORT: int = 65535
DEFAULT_SYS1_TOP_LOGPROBS: int = 5
DEFAULT_SYS2_REASONING_TOKENS: int = 256


class InferenceProtocolError(ValueError):
    """Raised when llama-server returns malformed, truncated, or capability-mismatched output."""


class InferenceSecurityError(PermissionError):
    """Raised when endpoint host, port, or session Bearer credential violates Layer 7."""


@dataclass(frozen=True, slots=True)
class ServerProps:
    """Validated capability snapshot from llama-server GET /props."""

    n_ctx: int
    vision_enabled: bool
    model_alias: str = ""


@dataclass(frozen=True, slots=True)
class TokenLogprob:
    """Selected token and top-k candidate log-probabilities."""

    token: str
    logprob: float
    top_logprobs: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class CompletionResult:
    """Validated non-streaming completion output with selected-token logprobs."""

    content: str
    finish_reason: str
    token_logprobs: tuple[TokenLogprob, ...]
    prompt_tokens: int
    completion_tokens: int
    cache_n: int


class InferenceTransport(Protocol):
    """Dependency-inverted JSON transport implemented by HttpxLoopbackTransport."""

    def get_json(
        self, path: str, *, headers: Mapping[str, str], timeout_s: float
    ) -> Mapping[str, object]: ...

    def post_json(
        self,
        path: str,
        *,
        payload: Mapping[str, object],
        headers: Mapping[str, str],
        timeout_s: float,
    ) -> Mapping[str, object]: ...


def validate_loopback_endpoint(host: str, port: int, api_key: str) -> str:
    """Enforce strict numeric 127.0.0.1 loopback, unprivileged port, and clean Bearer key."""
    if type(host) is not str or host != DEFAULT_LOOPBACK_HOST:
        raise InferenceSecurityError(
            f"inference host must be strictly {DEFAULT_LOOPBACK_HOST!r} (got {host!r})"
        )
    if type(port) is not int or not (MIN_EPHEMERAL_PORT <= port <= MAX_PORT):
        raise InferenceSecurityError(
            f"inference port must be in {MIN_EPHEMERAL_PORT}..{MAX_PORT} (got {port!r})"
        )
    if type(api_key) is not str or not api_key.strip():
        raise InferenceSecurityError("session Bearer api_key must be non-empty")
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F for ch in api_key):
        raise InferenceSecurityError("api_key must contain only printable ASCII non-space chars")
    return f"http://{host}:{port}"


def build_sys1_request(
    *,
    prompt: BuiltPrompt,
    grammar: str,
    max_tokens: int = SYS1_RESPONSE_RESERVE,
    has_images: bool = False,
) -> dict[str, object]:
    """Build the reference System 1 non-streaming GBNF + logprobs request payload."""
    _ = has_images
    if not isinstance(prompt, BuiltPrompt):
        raise TypeError("prompt must be a BuiltPrompt")
    if type(grammar) is not str or not grammar.strip():
        raise ValueError("grammar must be a non-empty GBNF string")
    if type(max_tokens) is not int or not (1 <= max_tokens <= SYS1_RESPONSE_RESERVE):
        raise ValueError(f"Sys1 max_tokens must be in 1..{SYS1_RESPONSE_RESERVE}")
    return {
        "messages": list(prompt.messages),
        "stream": False,
        "id_slot": 0,
        "cache_prompt": True,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "grammar": grammar,
        "logprobs": True,
        "top_logprobs": DEFAULT_SYS1_TOP_LOGPROBS,
        "post_sampling_probs": False,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def build_sys2_request(
    *,
    prompt: BuiltPrompt,
    max_tokens: int = SYS2_RESPONSE_RESERVE,
    reasoning_tokens: int = DEFAULT_SYS2_REASONING_TOKENS,
) -> dict[str, object]:
    """Build the System 2 thinking-enabled recovery request payload (no grammar)."""
    if not isinstance(prompt, BuiltPrompt):
        raise TypeError("prompt must be a BuiltPrompt")
    if type(max_tokens) is not int or not (1 <= max_tokens <= SYS2_RESPONSE_RESERVE):
        raise ValueError(f"Sys2 max_tokens must be in 1..{SYS2_RESPONSE_RESERVE}")
    if type(reasoning_tokens) is not int or not (1 <= reasoning_tokens < max_tokens):
        raise ValueError("reasoning_tokens must be positive and < max_tokens")
    return {
        "messages": list(prompt.messages),
        "stream": False,
        "id_slot": 0,
        "cache_prompt": True,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "reasoning_budget": reasoning_tokens,
        "chat_template_kwargs": {"enable_thinking": True},
    }


def build_chat_request(
    *,
    prompt: BuiltPrompt,
    max_tokens: int = 256,
) -> dict[str, object]:
    """Build a read-only conversational chat request (zero execution authority)."""
    if not isinstance(prompt, BuiltPrompt):
        raise TypeError("prompt must be a BuiltPrompt")
    if type(max_tokens) is not int or not (1 <= max_tokens <= 512):
        raise ValueError("chat max_tokens must be in 1..512")
    return {
        "messages": list(prompt.messages),
        "stream": False,
        "id_slot": 0,
        "cache_prompt": True,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def parse_server_props(raw: Mapping[str, object]) -> ServerProps:
    """Parse and validate GET /props from llama-server."""
    if not isinstance(raw, Mapping):
        raise InferenceProtocolError("props response must be a JSON object")
    gen_settings = raw.get("default_generation_settings")
    if not isinstance(gen_settings, Mapping):
        raise InferenceProtocolError("props missing default_generation_settings")
    n_ctx = gen_settings.get("n_ctx")
    if type(n_ctx) is not int or n_ctx <= 0:
        raise InferenceProtocolError(f"invalid n_ctx in props: {n_ctx!r}")

    modalities = raw.get("modalities")
    vision = False
    if isinstance(modalities, Mapping):
        raw_vis = modalities.get("vision", False)
        if type(raw_vis) is not bool:
            raise InferenceProtocolError(f"invalid modalities.vision: {raw_vis!r}")
        vision = raw_vis
    alias = raw.get("model_alias", "")
    model_alias = alias if type(alias) is str else ""
    return ServerProps(n_ctx=n_ctx, vision_enabled=vision, model_alias=model_alias)


def parse_chat_completion(
    raw: Mapping[str, object], *, allow_thinking: bool = False
) -> CompletionResult:
    """Validate a complete non-streaming /v1/chat/completions response."""
    if not isinstance(raw, Mapping):
        raise InferenceProtocolError("completion response must be a JSON object")
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise InferenceProtocolError("completion response missing choices[0]")
    choice = choices[0]
    finish_reason = choice.get("finish_reason")
    if finish_reason != "stop":
        raise InferenceProtocolError(
            f"completion must end with finish_reason='stop' (got {finish_reason!r})"
        )
    message = choice.get("message")
    if not isinstance(message, Mapping):
        raise InferenceProtocolError("choices[0] missing message object")
    content = message.get("content")
    if type(content) is not str or not content.strip():
        raise InferenceProtocolError("completion content must be a non-empty string")
    if not allow_thinking:
        if "<think>" in content or "</think>" in content:
            raise InferenceProtocolError("leaked <think> reasoning block in System 1 output")
    elif "<think>" in content or "</think>" in content:
        if "<think>" not in content or "</think>" not in content:
            raise InferenceProtocolError("unclosed or malformed <think> block in System 2 output")
        close_idx = content.rfind("</think>")
        if close_idx < content.find("<think>"):
            raise InferenceProtocolError("malformed </think> ordering in System 2 output")
        if not content[close_idx + len("</think>") :].strip():
            raise InferenceProtocolError("thinking-only output missing final command after </think>")

    parsed_lp: list[TokenLogprob] = []
    lp_obj = choice.get("logprobs")
    if isinstance(lp_obj, Mapping):
        lp_content = lp_obj.get("content")
        if isinstance(lp_content, list):
            for entry in lp_content:
                if not isinstance(entry, Mapping):
                    continue
                tok = entry.get("token")
                lp = entry.get("logprob")
                if type(tok) is not str or type(lp) not in (int, float):
                    continue
                assert isinstance(lp, (int, float))
                tops_raw = entry.get("top_logprobs")
                tops: list[tuple[str, float]] = []
                if isinstance(tops_raw, list):
                    for t_entry in tops_raw:
                        if isinstance(t_entry, Mapping):
                            tt = t_entry.get("token")
                            tlp = t_entry.get("logprob")
                            if type(tt) is str and type(tlp) in (int, float):
                                assert isinstance(tlp, (int, float))
                                tops.append((tt, float(tlp)))
                parsed_lp.append(
                    TokenLogprob(token=tok, logprob=float(lp), top_logprobs=tuple(tops))
                )

    usage = raw.get("usage")
    prompt_tokens = 0
    completion_tokens = 0
    if isinstance(usage, Mapping):
        pt = usage.get("prompt_tokens", 0)
        ct = usage.get("completion_tokens", 0)
        prompt_tokens = pt if type(pt) is int and pt >= 0 else 0
        completion_tokens = ct if type(ct) is int and ct >= 0 else 0

    timings = raw.get("timings")
    cache_n = 0
    if isinstance(timings, Mapping):
        cn = timings.get("cache_n", 0)
        cache_n = cn if type(cn) is int and cn >= 0 else 0

    return CompletionResult(
        content=content,
        finish_reason="stop",
        token_logprobs=tuple(parsed_lp),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_n=cache_n,
    )


def _prompt_contains_images(prompt: BuiltPrompt) -> bool:
    if prompt.budget.image_tokens > 0:
        return True
    for msg in prompt.messages:
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") == "image_url":
                    return True
    return False


class LlamaServerClient:
    """Authenticated loopback protocol client over an injected InferenceTransport."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        api_key: str,
        transport: InferenceTransport,
        default_timeout_s: float = 10.0,
    ) -> None:
        self._base_url = validate_loopback_endpoint(host, port, api_key)
        self._host = host
        self._port = port
        self._api_key = api_key
        self._transport = transport
        self._default_timeout_s = default_timeout_s
        self._props: ServerProps | None = None

    @property
    def base_url(self) -> str:
        return self._base_url

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._api_key}",
            "Host": f"{self._host}:{self._port}",
            "Content-Type": "application/json",
        }

    def fetch_props(self, *, timeout_s: float | None = None) -> ServerProps:
        raw = self._transport.get_json(
            "/props",
            headers=self._headers(),
            timeout_s=self._default_timeout_s if timeout_s is None else timeout_s,
        )
        props = parse_server_props(raw)
        self._props = props
        return props

    def _enforce_props_compatible(
        self, *, props: ServerProps, prompt: BuiltPrompt, has_images: bool
    ) -> None:
        if (has_images or _prompt_contains_images(prompt)) and not props.vision_enabled:
            raise InferenceProtocolError(
                "image request refused: active server profile does not support vision"
            )
        if prompt.budget.total_tokens > props.n_ctx:
            raise InferenceProtocolError(
                f"prompt tokens ({prompt.budget.total_tokens}) exceed server n_ctx ({props.n_ctx})"
            )

    def complete_sys1(
        self,
        *,
        prompt: BuiltPrompt,
        grammar: str,
        has_images: bool = False,
        max_tokens: int = SYS1_RESPONSE_RESERVE,
        timeout_s: float | None = None,
    ) -> CompletionResult:
        props = self._props if self._props is not None else self.fetch_props(timeout_s=timeout_s)
        self._enforce_props_compatible(props=props, prompt=prompt, has_images=has_images)
        payload = build_sys1_request(
            prompt=prompt,
            grammar=grammar,
            max_tokens=max_tokens,
            has_images=has_images,
        )
        raw = self._transport.post_json(
            "/v1/chat/completions",
            payload=payload,
            headers=self._headers(),
            timeout_s=self._default_timeout_s if timeout_s is None else timeout_s,
        )
        return parse_chat_completion(raw, allow_thinking=False)

    def complete_sys2(
        self,
        *,
        prompt: BuiltPrompt,
        max_tokens: int = SYS2_RESPONSE_RESERVE,
        reasoning_tokens: int = DEFAULT_SYS2_REASONING_TOKENS,
        timeout_s: float | None = None,
    ) -> CompletionResult:
        props = self._props if self._props is not None else self.fetch_props(timeout_s=timeout_s)
        self._enforce_props_compatible(props=props, prompt=prompt, has_images=False)
        payload = build_sys2_request(
            prompt=prompt,
            max_tokens=max_tokens,
            reasoning_tokens=reasoning_tokens,
        )
        raw = self._transport.post_json(
            "/v1/chat/completions",
            payload=payload,
            headers=self._headers(),
            timeout_s=self._default_timeout_s if timeout_s is None else timeout_s,
        )
        return parse_chat_completion(raw, allow_thinking=True)

    def complete_chat(
        self,
        *,
        prompt: BuiltPrompt,
        max_tokens: int = 256,
        timeout_s: float | None = None,
    ) -> CompletionResult:
        props = self._props if self._props is not None else self.fetch_props(timeout_s=timeout_s)
        self._enforce_props_compatible(props=props, prompt=prompt, has_images=False)
        payload = build_chat_request(prompt=prompt, max_tokens=max_tokens)
        raw = self._transport.post_json(
            "/v1/chat/completions",
            payload=payload,
            headers=self._headers(),
            timeout_s=self._default_timeout_s if timeout_s is None else timeout_s,
        )
        return parse_chat_completion(raw, allow_thinking=False)
