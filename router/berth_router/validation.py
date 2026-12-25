"""Request checks that must happen before a request counts as demand.

llama.cpp accepts some bad requests (it silently drops messages with an unknown
role) and answers others with 500, so its own checks are not enough. Only known
fields are let through: llama.cpp has extra ones, such as n_cmpl and id_slot, that
would get around the router's slot limit.
"""

import json
import math
from typing import Any

ROLES = {"system", "developer", "user", "assistant"}

# name: (types, minimum, maximum)
FIELDS: dict[str, tuple[tuple[type, ...], float | None, float | None]] = {
    "model": ((str,), None, None),
    "messages": ((list,), None, None),
    "temperature": ((int, float), 0, 2),
    "top_p": ((int, float), 0, 1),
    "top_k": ((int,), 0, 2**31 - 1),
    "min_p": ((int, float), 0, 1),
    "presence_penalty": ((int, float), -2, 2),
    "frequency_penalty": ((int, float), -2, 2),
    "max_tokens": ((int,), 1, 2**31 - 1),
    "max_completion_tokens": ((int,), 1, 2**31 - 1),
    # Several answers would take several of the few CPU slots.
    "n": ((int,), 1, 1),
    "seed": ((int,), 0, 2**32 - 1),
    "stream": ((bool,), None, None),
    "stream_options": ((dict,), None, None),
    "stop": ((str, list), None, None),
    "user": ((str,), None, None),
    "chat_template_kwargs": ((dict,), None, None),
    # Used by the benchmarks to fix the output length and rule out cache hits.
    "ignore_eos": ((bool,), None, None),
    "cache_prompt": ((bool,), None, None),
}


class InvalidRequest(Exception):
    pass


def _check_message(i: int, message: Any) -> None:
    if not isinstance(message, dict):
        raise InvalidRequest(f"messages[{i}] must be an object")
    if unknown := message.keys() - {"role", "content", "name"}:
        raise InvalidRequest(f"messages[{i}] has unsupported fields: {sorted(unknown)}")
    if message.get("role") not in ROLES:
        raise InvalidRequest(f"messages[{i}].role must be one of {sorted(ROLES)}")
    content = message.get("content")
    if isinstance(content, str):
        return
    if isinstance(content, list) and content:
        for part in content:
            if (
                not isinstance(part, dict)
                or part.get("type") != "text"
                or not isinstance(part.get("text"), str)
            ):
                raise InvalidRequest(f"messages[{i}].content supports only text parts")
        return
    raise InvalidRequest(f"messages[{i}].content must be a string or a list of text parts")


def _check_field(name: str, value: Any) -> None:
    types, low, high = FIELDS[name]
    # bool is a subclass of int in Python.
    if not isinstance(value, types) or (isinstance(value, bool) and bool not in types):
        raise InvalidRequest(f"{name} has the wrong type")
    if isinstance(value, float) and not math.isfinite(value):
        raise InvalidRequest(f"{name} must be a finite number")
    if (low is not None and value < low) or (high is not None and value > high):
        raise InvalidRequest(f"{name} is out of range")


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _only_bool(body: dict[str, Any], name: str, key: str) -> None:
    value = body.get(name) or {}
    if value.keys() - {key} or not isinstance(value.get(key, False), bool):
        raise InvalidRequest(f"{name} supports only {key}, true or false")


def parse(raw: bytes) -> dict[str, Any]:
    try:
        body = json.loads(raw, parse_constant=_reject_constant)
        # Half a surrogate pair is legal in a JSON escape but cannot be sent on.
        json.dumps(body, ensure_ascii=False).encode()
    except (ValueError, RecursionError) as error:
        raise InvalidRequest(f"the body is not valid JSON: {error}") from None
    if not isinstance(body, dict):
        raise InvalidRequest("the body must be a JSON object")
    if unknown := body.keys() - FIELDS.keys():
        raise InvalidRequest(f"unsupported fields: {sorted(unknown)}")
    body = {name: value for name, value in body.items() if value is not None}
    for name, value in body.items():
        _check_field(name, value)
    if "model" not in body:
        raise InvalidRequest("model is required")
    if not body.get("messages"):
        raise InvalidRequest("messages must be a nonempty list")
    for i, message in enumerate(body["messages"]):
        _check_message(i, message)
    stop = body.get("stop", [])
    if isinstance(stop, list) and not all(isinstance(item, str) for item in stop):
        raise InvalidRequest("stop must be a string or a list of strings")
    _only_bool(body, "stream_options", "include_usage")
    _only_bool(body, "chat_template_kwargs", "enable_thinking")
    return body
