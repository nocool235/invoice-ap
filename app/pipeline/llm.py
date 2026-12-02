"""Thin wrapper around the LLM SDK (Google Gemini or Anthropic Claude, see config.PROVIDER).

The model is only ever asked to *read* (extract fields, suggest a PO, write an
explanation). It never returns a decision."""
from __future__ import annotations

import base64
import time
from typing import TypeVar

import anthropic
from pydantic import BaseModel

from .. import config

T = TypeVar("T", bound=BaseModel)
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_client: anthropic.Anthropic | None = None


class LLMError(RuntimeError):
    pass


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.api_key(), max_retries=3, timeout=180.0)
    return _client


def pdf_block(path) -> dict:
    with open(path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("ascii")
    return {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}


def parse(output_format: type[T], system: str, content: list[dict] | str,
          effort: str = "medium", max_tokens: int = 16000) -> tuple[T, dict]:
    """Structured call. Returns (parsed model, metadata for the audit log).
    Dispatches to Gemini or Anthropic per config.PROVIDER; callers don't care which."""
    if config.PROVIDER == "gemini":
        return _parse_gemini(output_format, system, content, max_tokens)
    return _parse_anthropic(output_format, system, content, effort, max_tokens)


# --- Gemini ------------------------------------------------------------------
_gclient = None


def _gemini_client():
    global _gclient
    if _gclient is None:
        from google import genai
        from google.genai import types
        _gclient = genai.Client(api_key=config.api_key(),
                                http_options=types.HttpOptions(
                                    timeout=180_000,  # milliseconds
                                    retry_options=types.HttpRetryOptions(attempts=4, http_status_codes=[429, 500, 502, 503, 504])))
    return _gclient


def _gemini_parts(content: list[dict] | str) -> list:
    """Convert the Anthropic-style content blocks used by callers into Gemini parts."""
    from google.genai import types
    if isinstance(content, str):
        return [content]
    parts = []
    for block in content:
        if block.get("type") == "document":
            parts.append(types.Part.from_bytes(data=base64.standard_b64decode(block["source"]["data"]),
                                               mime_type=block["source"]["media_type"]))
        elif block.get("type") == "text":
            parts.append(block["text"])
    return parts


def _parse_gemini(output_format: type[T], system: str, content, max_tokens: int) -> tuple[T, dict]:
    from google.genai import errors, types
    t0 = time.perf_counter()
    try:
        resp = _gemini_client().models.generate_content(
            model=config.MODEL,
            contents=_gemini_parts(content),
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_schema=output_format,
                max_output_tokens=max_tokens,
            ),
        )
    except errors.ClientError as e:
        if e.code in (401, 403) or (e.code == 400 and "API key" in str(e)):
            raise LLMError(f"Gemini API key rejected ({e.code})") from e
        if e.code == 429:
            raise LLMError("Rate limited by the Gemini API") from e
        if e.code == 404:
            raise LLMError(f"Gemini model '{config.MODEL}' not found (set GEMINI_MODEL)") from e
        raise LLMError(f"Gemini API error {e.code}") from e
    except errors.APIError as e:
        raise LLMError(f"Gemini API error {e.code}") from e
    except Exception as e:  # network errors etc. — callers fall back to offline/HOLD
        raise LLMError(f"Could not reach the Gemini API ({type(e).__name__})") from e

    cand = (resp.candidates or [None])[0]
    reason = getattr(getattr(cand, "finish_reason", None), "name", None)
    if cand is None or reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"):
        raise LLMError(f"Model declined the request ({reason or 'blocked prompt'})")
    if reason == "MAX_TOKENS":
        raise LLMError("Response truncated (max_output_tokens)")
    parsed = resp.parsed
    if not isinstance(parsed, output_format):
        raise LLMError("Model returned no structured output")
    usage = resp.usage_metadata
    meta = {
        "model": resp.model_version or config.MODEL,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        "input_tokens": getattr(usage, "prompt_token_count", None) or 0,
        "output_tokens": (getattr(usage, "candidates_token_count", None) or 0)
        + (getattr(usage, "thoughts_token_count", None) or 0),
        "request_id": getattr(resp, "response_id", None),
    }
    return parsed, meta


# --- Anthropic ---------------------------------------------------------------
def _parse_anthropic(output_format: type[T], system: str, content: list[dict] | str,
                     effort: str, max_tokens: int) -> tuple[T, dict]:
    t0 = time.perf_counter()
    try:
        resp = client().beta.messages.parse(
            model=config.MODEL,
            max_tokens=max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",  # server-side re-run on another model if a safety classifier declines
            system=system,
            messages=[{"role": "user", "content": content}],
            output_format=output_format,
            output_config={"effort": effort},
        )
    except anthropic.AuthenticationError as e:
        raise LLMError("Anthropic API key rejected (401)") from e
    except anthropic.RateLimitError as e:
        raise LLMError("Rate limited by the Anthropic API") from e
    except anthropic.BadRequestError as e:
        raise LLMError(f"Bad request: {e.message}") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"Anthropic API error {e.status_code}") from e
    except anthropic.APIConnectionError as e:
        raise LLMError("Could not reach the Anthropic API") from e

    if resp.stop_reason == "refusal":
        raise LLMError("Model declined the request")
    if resp.stop_reason == "max_tokens":
        raise LLMError("Response truncated (max_tokens)")
    parsed = resp.parsed_output
    if parsed is None:
        raise LLMError("Model returned no structured output")
    meta = {
        "model": resp.model,
        "latency_ms": int((time.perf_counter() - t0) * 1000),
        "input_tokens": resp.usage.input_tokens,
        "output_tokens": resp.usage.output_tokens,
        "request_id": getattr(resp, "_request_id", None),
    }
    return parsed, meta
