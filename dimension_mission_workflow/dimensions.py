"""`discover-dimensions`: suggest dimensions per supercategory and merge them into one list.

The merged list has the same format as `inputs/dimensions.json`.
"""

from __future__ import annotations

import json

from .catalog import cited_product_ids, prompt_sample
from .llm import run_batches
from .reference import clean, normalize_dimension


MAX_PROPOSALS = 20
MAX_NEW_VALUES = 25


def _brief(text, limit=240):
    """First sentence of a long definition, so the full vocabulary fits in a prompt."""
    sentence = text.split(". ")[0].rstrip(".") + "."
    return sentence if len(sentence) <= limit else sentence[: limit - 1] + "…"


def _known_row(dimension, description):
    return {
        "dimension_id": dimension["dimension_id"],
        "value_type": dimension["value_type"],
        "description": description,
        "values": [row["value"] for row in dimension["values"]],
    }


def _discovery_payload(profile, sample, known, assigned_ids):
    payload = {
        "discovery_mode": "gaps" if known is not None else "from_scratch",
        "super_category": profile["super_category"],
        "product_count": profile["product_count"],
        "shelf_counts": profile["shelf_counts"],
        "sample_products": sample,
    }
    if known is not None:
        payload["existing_dimensions_for_super_category"] = [
            _known_row(known[key], known[key]["description"]) for key in sorted(assigned_ids)
        ]
        payload["known_dimension_vocabulary"] = [
            _known_row(row, _brief(row["description"]))
            for key, row in sorted(known.items())
            if key not in assigned_ids
        ]
    return payload


def _fitted_payload(profile, known, assigned_ids, prompt, max_prompt_chars):
    """The discovery payload, with products dropped from the fullest shelves until it fits.

    Returns `(payload, ids, dropped)`. Size is measured the way the Qwen client
    measures it. If the payload is still too large with no products left (the
    dimension lists alone exceed the limit), the client refuses the call and the
    supercategory is reported as failed.
    """
    samples = {shelf: list(rows) for shelf, rows in profile["sample_products"].items()}
    dropped = 0
    while True:
        sample, ids = prompt_sample(samples, numbered=True)
        payload = _discovery_payload(profile, sample, known, assigned_ids)
        size = len(prompt) + len(json.dumps(payload, ensure_ascii=False, sort_keys=True))
        if not max_prompt_chars or size <= max_prompt_chars or not samples:
            return payload, ids, dropped
        shelf = max(samples, key=lambda name: (len(samples[name]), name))
        samples[shelf].pop()
        dropped += 1
        if not samples[shelf]:
            del samples[shelf]


def _with_new_values(row, current, assigned):
    """A known dimension plus the values this answer adds to it.

    Returns `(dimension, suggestion_type, new_values)`, or None when a
    dimension already assigned here comes back with nothing new.
    """
    dimension_id = current["dimension_id"]
    existing = {value["value"] for value in current["values"]}
    added, names = [], set()
    for item in row.get("new_values") or row.get("values") or []:
        value = str(item.get("value") if isinstance(item, dict) else item).strip()
        if value not in existing and value not in names:
            names.add(value)
            added.append(item if isinstance(item, dict) else {"value": value})
    if len(added) > MAX_NEW_VALUES:
        raise ValueError(f"{dimension_id}: more than {MAX_NEW_VALUES} new values proposed")
    if added and current["value_type"] == "boolean":
        raise ValueError(f"{dimension_id}: a boolean dimension cannot get values")
    if assigned and not added:
        return None
    dimension = normalize_dimension({**current, "values": current["values"] + added})
    new_values = [value["value"] for value in dimension["values"][len(current["values"]):]]
    return dimension, "new_values" if assigned else "known_dimension_gap", new_values


def _parse_discovery(response, profile, ids, known, assigned_ids):
    """One row per proposal. An invalid proposal becomes `{..., "error"}` instead
    of failing the whole answer, so one bad proposal does not lose the rest."""
    rows = response.get("dimensions")
    if not isinstance(rows, list):
        raise ValueError("response field 'dimensions' must be a list")
    seen, output = set(), []
    for row in rows[:MAX_PROPOSALS]:  # proposals come strongest first
        dimension_id = str(row.get("dimension_id") or "").strip() if isinstance(row, dict) else ""
        if dimension_id in seen:
            continue  # repeated in this answer: keep the first
        seen.add(dimension_id)
        try:
            proposal = _proposal(row, dimension_id, profile, ids, known, assigned_ids)
        except ValueError as error:
            output.append({"super_category": profile["super_category"], "dimension_id": dimension_id, "error": str(error)})
            continue
        if proposal is not None:
            output.append(proposal)
    return output


def _proposal(row, dimension_id, profile, ids, known, assigned_ids):
    """A checked suggestion row, None when it adds nothing, or ValueError."""
    if not isinstance(row, dict):
        raise ValueError("a proposal must be a JSON object")
    if known is not None and dimension_id in known:
        result = _with_new_values(row, known[dimension_id], dimension_id in assigned_ids)
        if result is None:
            return None  # already assigned here and nothing new
        dimension, suggestion_type, new_values = result
    else:
        dimension = normalize_dimension(
            {
                "dimension_id": dimension_id,
                "description": row.get("description"),
                "does_not_apply_when": row.get("does_not_apply_when"),
                "value_type": row.get("value_type"),
                "values": row.get("values") or [],
            }
        )
        if len(dimension["values"]) > MAX_NEW_VALUES:
            raise ValueError(f"{dimension_id}: more than {MAX_NEW_VALUES} values proposed")
        suggestion_type = "new_dimension"
        new_values = [value["value"] for value in dimension["values"]]

    evidence_ids = cited_product_ids(row.get("evidence_products"), ids, strict=True)
    if not evidence_ids:
        raise ValueError(f"{dimension_id}: evidence_products must cite sample products")
    why = clean(row.get("why_explorable"))
    if not why:
        raise ValueError(f"{dimension_id}: why_explorable is required")
    return {
        "super_category": profile["super_category"],
        "dimension_id": dimension_id,
        "suggestion_type": suggestion_type,
        "new_values": new_values,
        "why_explorable": why,
        "evidence_product_ids": evidence_ids,
        "dimension": dimension,
    }


def discover_dimensions(
    profiles, client, prompt, max_concurrent=6, existing_dimensions=None, max_prompt_chars=None
):
    """Suggest dimensions per supercategory from sampled catalog evidence.

    With `existing_dimensions` (checked rows), only gaps are requested: new
    dimensions, known dimensions that also fit here, and new values for known
    dimensions. A known dimension keeps its definition; new values are added
    to it.

    A prompt above `max_prompt_chars` sends fewer sample products: the last
    ones of the fullest shelves are left out until it fits.

    Returns `(suggestions, failures, trimmed)`: one suggestion per
    supercategory and dimension with its evidence, the supercategories whose
    answer never validated, and how many sample products each trimmed
    supercategory left out.
    """
    known = None
    if existing_dimensions is not None:
        known = {row["dimension_id"]: row for row in existing_dimensions}

    trimmed = {}

    def run_one(batch):
        profile = batch[0]
        assigned = set()
        if known is not None:
            assigned = {
                key
                for key, row in known.items()
                if profile["super_category"] in row["applicable_super_categories"]
            }
        payload, ids, dropped = _fitted_payload(profile, known, assigned, prompt, max_prompt_chars)
        if dropped:
            trimmed[profile["super_category"]] = dropped
        return client.chat_json(
            "dimension_discovery",
            prompt,
            payload,
            lambda response: _parse_discovery(response, profile, ids, known, assigned),
        )

    rows, failures = run_batches(
        [[profile] for profile in profiles],
        run_one,
        lambda profile: {"super_category": profile["super_category"]},
        max_concurrent,
    )
    suggestions = [row for row in rows if "error" not in row]
    failures += [row for row in rows if "error" in row]  # single invalid proposals
    suggestions.sort(key=lambda row: (row["dimension_id"], row["super_category"]))
    failures.sort(key=lambda row: (row["super_category"], row.get("dimension_id", "")))
    return suggestions, failures, dict(sorted(trimmed.items()))


def merge_dimensions(suggestions, existing_dimensions=None):
    """One row per dimension, in the `inputs/dimensions.json` format.

    Starts from `existing_dimensions` (if given). A dimension suggested for
    several supercategories gets all of them and the union of their values;
    the first definition seen is kept. A suggestion whose `value_type` differs
    from that definition adds its supercategory but not its values, so the
    result always loads.
    """
    merged = {
        row["dimension_id"]: {**row, "values": list(row["values"])}
        for row in existing_dimensions or []
    }
    for suggestion in suggestions:
        dimension = suggestion["dimension"]
        current = merged.setdefault(
            dimension["dimension_id"],
            {**dimension, "values": [], "applicable_super_categories": []},
        )
        known = {row["value"] for row in current["values"]}
        if dimension["value_type"] == current["value_type"]:
            current["values"] += [row for row in dimension["values"] if row["value"] not in known]
        current["applicable_super_categories"] = sorted(
            set(current["applicable_super_categories"]) | {suggestion["super_category"]}
        )
    return [merged[key] for key in sorted(merged)]
