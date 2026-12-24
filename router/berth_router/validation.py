"""Request checks that must happen before a request counts as demand.

llama.cpp accepts some bad requests (it silently drops messages with an unknown
role) and answers others with 500, so its own checks are not enough.
"""

import json
from typing import Any

ROLES = {"system", "developer", "user", "assistant", "tool"}

# name: (types, minimum, maximum). Type errors here would otherwise only show up
# after the request had already been counted.
FIELDS: dict[str, tuple[tuple[type, ...], float | None, float | None]] = {
    "temperature": ((int, float), 0, 2),
    "top_p": ((int, float), 0, 1),
    "presence_penalty": ((int, float), -2, 2),
    "frequency_penalty": ((int, float), -2, 2),
    "max_tokens": ((int,), 1, None),
    "max_completion_tokens": ((int,), 1, None),
    "seed": ((int,), None, None),
    "stream": ((bool,), None, None),
    "stream_options": ((dict,), None, None),
    "stop": ((str, list), None, None),
    "chat_template_kwargs": ((dict,), None, None),
}


class InvalidRequest(Exception):
    pass


def _check_message(i: int, message: Any) -> None:
    if not isinstance(message, dict):
        raise InvalidRequest(f"messages[{i}] must be an object")
    role = message.get("role")
    if role not in ROLES:
        raise InvalidRequest(f"messages[{i}].role must be one of {sorted(ROLES)}")
    content = message.get("content")
    if isinstance(content, str):
        return
    if content is None and role == "assistant" and message.get("tool_calls"):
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


def parse(raw: bytes) -> dict[str, Any]:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError) as error:
        raise InvalidRequest(f"the body is not valid JSON: {error}") from None
    if not isinstance(body, dict):
        raise InvalidRequest("the body must be a JSON object")
    if not isinstance(body.get("model"), str):
        raise InvalidRequest("model must be a string")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise InvalidRequest("messages must be a nonempty list")
    for i, message in enumerate(messages):
        _check_message(i, message)
    for name, (types, low, high) in FIELDS.items():
        value = body.get(name)
        if value is None:
            continue
        # bool is a subclass of int in Python.
        if not isinstance(value, types) or (isinstance(value, bool) and bool not in types):
            raise InvalidRequest(f"{name} has the wrong type")
        if (low is not None and value < low) or (high is not None and value > high):
            raise InvalidRequest(f"{name} is out of range")
    if body.get("n") not in (None, 1):
        # Several answers would take several of the few CPU slots.
        raise InvalidRequest("n must be 1")
    return body
