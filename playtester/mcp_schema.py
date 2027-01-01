"""Validate MCP calls against the same schemas clients receive from tools/list."""

from __future__ import annotations

import math

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from jsonschema.validators import extend

# Draft 2020-12 considers 1.0 an integer. Frame indices, controller counts and
# other integer inputs go directly to Python APIs that require an actual int.
# The stdlib JSON decoder also accepts non-finite floats, which JSON excludes.
_Validator = extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine_many(
        {
            "object": lambda _, value: (
                isinstance(value, dict) and all(isinstance(key, str) for key in value)
            ),
            "integer": lambda _, value: type(value) is int,
            "number": lambda _, value: (
                type(value) is int or (type(value) is float and math.isfinite(value))
            ),
        }
    ),
)


def validators(tools: list[dict]) -> dict:
    """Check the declarations once when the server starts."""
    result = {}
    for tool in tools:
        name, schema = tool["name"], tool["inputSchema"]
        if name in result:
            raise ValueError(f"Duplicate tool {name!r}")
        _Validator.check_schema(schema)
        result[name] = _Validator(schema)
    return result


def validate(validators: dict, name: str, args: object) -> None:
    if not isinstance(name, str) or name not in validators:
        raise ValueError(f"Unknown tool {name!r}")
    error = best_match(validators[name].iter_errors(args))
    if error is None:
        return
    message = error.message
    if error.context and all(c.validator == "type" for c in error.context):
        types = " or ".join(c.validator_value for c in error.context)
        message = f"expected {types}, got {error.instance!r}"
    elif error.validator == "pattern":
        description = error.schema.get("description")
        if not description and error.parent:
            description = error.parent.schema.get("description")
        if description:
            message = f"{error.instance!r} is invalid. {description}"
    elif error.validator == "not" and "description" in error.schema:
        message = error.schema["description"]
    raise ValueError(f"{name} arguments{error.json_path[1:]}: {message}")
