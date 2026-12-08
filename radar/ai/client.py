"""The one module that calls the model API.

The `anthropic` package is imported only when a call is made, so the rest of
Repo Radar runs on the standard library. The key is read from the environment
by the SDK and is never logged or stored.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


class ModelError(RuntimeError):
    """The model call failed. `fatal` means no later call in this run can succeed either."""

    def __init__(self, message: str, fatal: bool = False):
        super().__init__(message)
        self.fatal = fatal


@dataclass
class Reply:
    data: dict | None
    stop_reason: str | None
    usage: dict = field(default_factory=dict)
    model: str = ""


def is_fatal(status: object) -> bool:
    """A client error (bad key, no credit, spend limit, bad request) repeats on every call;
    timeouts, rate limits, server errors and lost connections may not."""
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 429)


def has_key(environ: dict | None = None) -> bool:
    return bool((environ if environ is not None else os.environ).get("ANTHROPIC_API_KEY"))


def _usage(usage) -> dict:
    names = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    return {name: int(getattr(usage, name, 0) or 0) for name in names}


def ask_json(*, model: str, system: str, user: str, schema: dict, max_tokens: int, effort: str) -> Reply:
    """One structured-output request. The stable system text is marked for caching."""
    import anthropic

    # No hidden retries: every attempt must pass the budget guard first.
    client = anthropic.Anthropic(max_retries=0)
    try:
        message = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.APIError as error:
        raise ModelError(f"{type(error).__name__}: {getattr(error, 'status_code', '')}".strip(),
                         is_fatal(getattr(error, "status_code", None))) from error
    usage = _usage(message.usage)
    if message.stop_reason != "end_turn":
        return Reply(None, message.stop_reason, usage, message.model)
    text = "".join(block.text for block in message.content if block.type == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    return Reply(data if isinstance(data, dict) else None, message.stop_reason, usage, message.model)
