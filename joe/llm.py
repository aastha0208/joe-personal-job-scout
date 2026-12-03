"""Thin LLM wrapper: structured output (JSON schema) with an on-disk cache.

The cache means a rerun of the evals costs nothing and returns identical traces, so a
change in results is always caused by a change in code, prompt or model, not by sampling luck.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

DEFAULT_MODEL = os.environ.get("JOE_MODEL", "claude-sonnet-5-5")
def _default_cache() -> Path:
    """Cached model responses contain personal data, so keep them out of the (possibly synced) project
    folder: %LOCALAPPDATA% on Windows (never roamed or synced), ~/.cache elsewhere."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "job-opportunity-evaluator" / "llm-cache"


CACHE_DIR = Path(os.environ.get("JOE_CACHE_DIR") or _default_cache())


class LLM(Protocol):
    model: str

    def structured(self, system: str, user: str, schema: type[T], name: str) -> T: ...


class AnthropicLLM:
    def __init__(self, model: str = DEFAULT_MODEL, use_cache: bool = True):
        import anthropic  # imported lazily so tests don't need it

        from .secrets import ANTHROPIC_KEY, client_kwargs, get_secret

        key = get_secret(ANTHROPIC_KEY)
        if not key:
            raise RuntimeError("No Anthropic API key found. Run: joe set-key")
        self.client = anthropic.Anthropic(**client_kwargs(key))
        self.model = model
        self.use_cache = use_cache

    def _key(self, *parts: str) -> str:
        h = hashlib.sha256("\x1f".join((self.model, *parts)).encode()).hexdigest()[:24]
        return h

    def structured(self, system: str, user: str, schema: type[T], name: str) -> T:
        key = self._key(system, user, name, json.dumps(schema.model_json_schema(), sort_keys=True))
        path = CACHE_DIR / f"{name}-{key}.json"
        if self.use_cache and path.exists():
            try:
                return schema.model_validate_json(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                pass  # empty or broken cache file (e.g. left by a crashed save): ask the model again

        # Structured outputs (output_config.format = json_schema). The SDK converts the Pydantic schema
        # to what the API accepts and validates the reply against the original model.
        resp = self.client.messages.parse(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_format=schema,
        )
        if resp.stop_reason == "max_tokens":
            raise RuntimeError(f"{name}: the answer was cut off (max_tokens); try again")
        if resp.stop_reason == "refusal":
            raise RuntimeError(f"{name}: the model declined to answer")
        result = resp.parsed_output
        if result is None:
            raise RuntimeError(f"{name}: no structured output in the response")
        if self.use_cache:
            # Write to a temp file and swap it in, so a crash never leaves a half-written cache file.
            # A failed save must not lose an answer that has already been paid for.
            tmp = path.with_suffix(".tmp")
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp.write_text(result.model_dump_json(indent=1), encoding="utf-8")
                os.replace(tmp, path)
            except (OSError, ValueError):
                tmp.unlink(missing_ok=True)
        return result


class ScriptedLLM:
    """Returns pre-written responses keyed by tool name. Used in tests and offline demos."""

    model = "scripted"

    def __init__(self, responses: dict[str, dict]):
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def structured(self, system: str, user: str, schema: type[T], name: str) -> T:
        self.calls.append((name, user))
        return schema.model_validate(self.responses[name])
