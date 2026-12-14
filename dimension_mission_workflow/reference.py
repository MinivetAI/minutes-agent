"""The dimensions file: ID rules, reading, checking and writing.

One format is used everywhere: `inputs/dimensions.json` and the `discover-dimensions`
output (`outputs/dimensions/dimensions.json`) both hold rows like

    {"dimension_id", "value_type", "description", "does_not_apply_when",
     "values": ["vitamin_c", ...], "value_explanations": {"vitamin_c": "..."},
     "applicable_super_categories", "mission_eligible", "mission_priority"}

In code, a checked dimension carries values as `{"value", "description"}`
objects so the meaning of each value travels with it into prompts.
"""

from __future__ import annotations

import re

from .io import read_json, write_json


DIMENSION_ID = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
VALUE_ID = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")


def clean(value):
    return " ".join(str(value or "").split())


def normalize_dimension(row):
    """Check a dimension row and return it in code form, or raise ValueError.

    Accepts values as strings (with `value_explanations`) or as
    `{"value", "description"}` objects (as the discovery model returns them).
    """
    dimension_id = str(row.get("dimension_id") or "").strip()
    if not DIMENSION_ID.fullmatch(dimension_id):
        raise ValueError(f"invalid dimension_id {dimension_id!r}")
    value_type = row.get("value_type")
    if value_type not in {"boolean", "list"}:
        raise ValueError(f"{dimension_id}: value_type must be 'boolean' or 'list'")
    description = clean(row.get("description"))
    if not description:
        raise ValueError(f"{dimension_id}: description is required")

    explanations = row.get("value_explanations") or {}
    values, seen = [], set()
    for item in row.get("values") or []:
        if isinstance(item, dict):
            value, meaning = str(item.get("value") or "").strip(), clean(item.get("description"))
        else:
            value = str(item).strip()
            meaning = clean(explanations.get(value))
        if not VALUE_ID.fullmatch(value) or value in seen:
            raise ValueError(f"{dimension_id}: invalid or duplicate value {value!r}")
        seen.add(value)
        values.append({"value": value, "description": meaning} if meaning else {"value": value})
    unknown = sorted(set(explanations) - seen)
    if unknown:
        raise ValueError(f"{dimension_id}: value_explanations name unknown values {unknown}")
    if value_type == "boolean" and values:
        raise ValueError(f"{dimension_id}: a boolean dimension cannot have values")
    if value_type == "list" and not values:
        raise ValueError(f"{dimension_id}: a list dimension needs values")

    eligible = row.get("mission_eligible", True)
    if not isinstance(eligible, bool):
        raise ValueError(f"{dimension_id}: mission_eligible must be true or false")
    priority = row.get("mission_priority", 0.5)
    if isinstance(priority, bool) or not isinstance(priority, (int, float)) or not 0 <= priority <= 1:
        raise ValueError(f"{dimension_id}: mission_priority must be a number from 0 to 1")

    output = {
        "dimension_id": dimension_id,
        "description": description,
        "value_type": value_type,
        "values": values,
        "applicable_super_categories": sorted(
            {clean(value) for value in row.get("applicable_super_categories") or [] if clean(value)}
        ),
        "mission_eligible": eligible,
        "mission_priority": float(priority),
    }
    does_not_apply_when = clean(row.get("does_not_apply_when"))
    if does_not_apply_when:
        output["does_not_apply_when"] = does_not_apply_when
    return output


def file_row(dimension):
    """A checked dimension in the format of `inputs/dimensions.json`."""
    return {
        "dimension_id": dimension["dimension_id"],
        "value_type": dimension["value_type"],
        "description": dimension["description"],
        "does_not_apply_when": dimension.get("does_not_apply_when"),
        "values": [row["value"] for row in dimension["values"]],
        "value_explanations": {
            row["value"]: row["description"] for row in dimension["values"] if row.get("description")
        },
        "applicable_super_categories": dimension["applicable_super_categories"],
        "mission_eligible": dimension["mission_eligible"],
        "mission_priority": dimension["mission_priority"],
    }


def dimension_context(dimension, values=None):
    """The part of a dimension that model prompts need, with chosen values."""
    output = {
        "dimension_id": dimension["dimension_id"],
        "description": dimension["description"],
        "value_type": dimension["value_type"],
    }
    if dimension.get("does_not_apply_when"):
        output["does_not_apply_when"] = dimension["does_not_apply_when"]
    if dimension["value_type"] == "list":
        output["values"] = dimension["values"] if values is None else values
    return output


def load_dimensions(path):
    """Read and check a dimensions file (`{"dimensions": [...]}`)."""
    payload = read_json(path)
    rows = payload.get("dimensions") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError(f"{path}: expected {{\"dimensions\": [...]}}")
    output, errors, seen = [], [], set()
    for index, row in enumerate(rows, start=1):
        try:
            dimension = normalize_dimension(row)
        except ValueError as error:
            errors.append(f"{path} dimension {index}: {error}")
            continue
        if dimension["dimension_id"] in seen:
            errors.append(f"{path} dimension {index}: duplicate {dimension['dimension_id']!r}")
            continue
        seen.add(dimension["dimension_id"])
        output.append(dimension)
    if errors:
        raise ValueError("\n".join(errors))
    return output


def write_dimensions(dimensions, path):
    rows = sorted(dimensions, key=lambda row: row["dimension_id"])
    write_json({"dimensions": [file_row(row) for row in rows]}, path)
