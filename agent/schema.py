"""Compact JSON schemas for tool arguments.

Pydantic's schemas carry auto-generated titles and spell optional fields as
anyOf [X, null]. Every tool definition is part of the prompt on every call, and
brigit reads prompts slowly on CPU, so strip what the model does not need. Limits
(minimum, maxLength, extra fields...) are still enforced when the arguments are
validated, and a broken limit comes back to the model as a clear error.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# Keys left out of what the model sees; Pydantic still checks them.
DROPPED = {
    "additionalProperties",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
}


def compact_schema(model: type[BaseModel]) -> dict[str, Any]:
    return _compact(model.model_json_schema())


def _compact(node: Any) -> Any:
    if isinstance(node, list):
        return [_compact(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key == "title" and isinstance(value, str):
            continue
        if key == "default" and value is None:
            continue
        if key in DROPPED:
            continue
        out[key] = _compact(value)
    if "properties" in out:  # an object's docstring is a note to us, not to the model
        out.pop("description", None)
    any_of = out.get("anyOf")
    if isinstance(any_of, list) and len(any_of) == 2 and {"type": "null"} in any_of:
        (other,) = [option for option in any_of if option != {"type": "null"}]
        del out["anyOf"]
        out = {**other, **out}
    return out
