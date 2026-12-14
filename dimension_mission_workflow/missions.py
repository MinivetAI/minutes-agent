"""`generate-missions` steps 4-7: missions from the dimensions that apply to each cut.

4. `generate_candidates`: every value alone, plus a capped set of
   two-dimension pairs. Different dimensions are AND; one value per dimension.
   `scope_candidates`: the verticals that carry all of a candidate's values,
   and the deepest taxonomy path they share (its scope).
5. `judge_candidates` (strict): is it possible and coherent in the cut?
6. `judge_candidates` (shopper value): would a shopper seek this row?
7. `author_missions`: name and description for the survivors only.

Step numbers match the README.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections import defaultdict

from .catalog import TAXONOMY_FIELDS, cut_context
from .llm import run_batches
from .reference import clean, dimension_context

STRICT_REASON_CODES = {
    "physically_impossible",
    "category_mismatch",
    "contradictory_predicates",
    "not_a_shopper_intent",
    "tautology_or_standard_feature",
    "arbitrary_intersection",
    "unsafe_or_misleading",
}

SHOPPER_REASON_CODES = {
    "weak_shopper_value",
    "attribute_not_purchase_driver",
    "incoherent_result_set",
    "not_a_shopper_intent",
    "tautology_or_standard_feature",
}

MIN_NAME_WORDS, MAX_NAME_WORDS = 2, 6


def _slug(value):
    return re.sub(r"[^a-z0-9]+", "_", str(value).casefold()).strip("_")


def _candidate_id(cut_id, axes):
    """Readable, stable and always a valid mission ID."""
    signature = "|".join(
        f"{axis['dimension_id']}={'+'.join(row['value'] for row in axis['values']) or 'true'}"
        for axis in axes
    )
    digest = hashlib.sha256(f"{cut_id}|{signature}".encode("utf-8")).hexdigest()[:10]
    labels = [
        value
        for axis in axes
        for value in ([row["value"] for row in axis["values"]] or [axis["dimension_id"]])
    ]
    cut_part = _slug(cut_id.split("/")[-1]) or "cut"
    label_part = _slug("_".join(labels))[:72].strip("_") or "mission"
    return f"{cut_part}__{label_part}__{digest}"


def _axis(row, value=None):
    """One predicate: a dimension with one value, or a firing boolean."""
    axis = {
        "dimension_id": row["dimension_id"],
        "description": row["description"],
        "value_type": row["value_type"],
        "values": [value] if value else [],
    }
    if row.get("does_not_apply_when"):
        axis["does_not_apply_when"] = row["does_not_apply_when"]
    return axis


def _candidate(cut, axes):
    axes = sorted(axes, key=lambda axis: axis["dimension_id"])
    return {
        "candidate_id": _candidate_id(cut["cut_id"], axes),
        "cut_id": cut["cut_id"],
        "generation_rule": "single_dimension" if len(axes) == 1 else "dimension_pair",
        "dimensions": axes,
    }


def _options(row, limit):
    """The values a dimension contributes, in the order the cut check ranked them (strongest first)."""
    if row["value_type"] == "boolean":
        return [_axis(row)]
    return [_axis(row, value) for value in row["values"][:limit]]


def _with_definition(row, dimensions_by_id):
    """A cut-dimension row plus the dimension's definition and value meanings."""
    dimension = dimensions_by_id.get(row["dimension_id"])
    if dimension is None:
        raise ValueError(
            f"{row['cut_id']}: dimension {row['dimension_id']!r} is not in the dimensions file"
        )
    meanings = {value["value"]: value for value in dimension["values"]}
    values = [meanings[name] for name in row.get("applicable_values") or [] if name in meanings]
    return {
        "cut_id": row["cut_id"],
        **dimension_context(dimension, values),
        "mission_priority": dimension["mission_priority"],
    }


def generate_candidates(cuts, cut_dimensions, dimensions, settings):
    """Every single value, then the strongest value pairs across dimensions.

    `cut_dimensions` are the rows of `cut_dimensions.jsonl`; definitions and
    value meanings come from `dimensions`. Values keep their order in the row
    (strongest first).

    Pairs: rank dimensions by mission_priority, keep the top
    `max_dimensions_for_pairs`, and from each dimension pair take the
    `max_candidates_per_dimension_pair` combinations of their leading values.
    Pairs are then capped per cut, highest combined priority first.
    """
    value_cap = int(settings.get("max_values_per_dimension", 25))
    dimension_cap = int(settings.get("max_dimensions_for_pairs", 18))
    per_pair = int(settings.get("max_candidates_per_dimension_pair", 2))
    pair_cap = int(settings.get("max_pair_candidates_per_cut", 120))

    cuts_by_id = {cut["cut_id"]: cut for cut in cuts}
    dimensions_by_id = {row["dimension_id"]: row for row in dimensions}
    by_cut = defaultdict(dict)
    for row in cut_dimensions:
        if row["cut_id"] not in cuts_by_id:
            raise ValueError(f"cut {row['cut_id']!r} is not in mission_cut_registry.json")
        by_cut[row["cut_id"]][row["dimension_id"]] = _with_definition(row, dimensions_by_id)

    candidates, report = [], {"per_cut": {}}
    for cut_id in sorted(by_cut):
        cut, rows = cuts_by_id[cut_id], by_cut[cut_id]
        singles = [
            _candidate(cut, [axis]) for row in rows.values() for axis in _options(row, value_cap)
        ]

        ranked = sorted(rows.values(), key=lambda row: (-row["mission_priority"], row["dimension_id"]))
        pairs = []
        for left, right in itertools.combinations(ranked[:dimension_cap], 2):
            combos = sorted(
                itertools.product(
                    enumerate(_options(left, value_cap)),
                    enumerate(_options(right, value_cap)),
                ),
                key=lambda combo: (combo[0][0] + combo[1][0], combo[0][0]),
            )[:per_pair]
            priority = left["mission_priority"] + right["mission_priority"]
            for (i, first), (j, second) in combos:
                pairs.append((-priority, i + j, left["dimension_id"], right["dimension_id"], i, first, second))
        pairs.sort(key=lambda item: item[:5])
        selected = [_candidate(cut, [item[5], item[6]]) for item in pairs[:pair_cap]]

        candidates.extend(singles + selected)
        report["per_cut"][cut_id] = {
            "singles": len(singles),
            "pairs": len(selected),
            "pairs_before_cap": len(pairs),
        }

    ids = [row["candidate_id"] for row in candidates]
    if len(ids) != len(set(ids)):
        raise ValueError("candidate ID collision")
    report["candidates"] = len(candidates)
    report["singles"] = sum(row["generation_rule"] == "single_dimension" for row in candidates)
    report["pairs"] = len(candidates) - report["singles"]
    return candidates, report


def _cut_batches(candidates, batch_size):
    by_cut = defaultdict(list)
    for row in candidates:
        by_cut[row["cut_id"]].append(row)
    return [
        rows[start : start + batch_size]
        for cut_id in sorted(by_cut)
        for rows in [sorted(by_cut[cut_id], key=lambda row: row["candidate_id"])]
        for start in range(0, len(rows), batch_size)
    ]


def _prompt_candidate(candidate):
    """What judges and the author see: the filter and, when known, where it applies."""
    row = {"candidate_id": candidate["candidate_id"], "dimensions": candidate["dimensions"]}
    if candidate.get("applicable_verticals"):
        row["applicable_verticals"] = [path.split("/")[-1] for path in candidate["applicable_verticals"]]
    return row


def _rows_by_candidate(response, field, batch):
    rows = response.get(field)
    if not isinstance(rows, list):
        raise ValueError(f"response field {field!r} must be a list")
    expected = {row["candidate_id"] for row in batch}
    output = {}
    for row in rows:
        candidate_id = str(row.get("candidate_id") or "") if isinstance(row, dict) else ""
        if candidate_id not in expected or candidate_id in output:
            raise ValueError(f"unknown or duplicate candidate_id {candidate_id!r}")
        output[candidate_id] = row
    missing = sorted(expected - set(output))
    if missing:
        raise ValueError(f"missing candidate_ids {missing}")
    return output


def _run_per_cut(candidates, cuts, client, prompt, stage, field, parse_row, batch_size, max_concurrent):
    """Send each cut's candidates in batches; parse one row per candidate."""
    cuts_by_id = {cut["cut_id"]: cut for cut in cuts}

    def run_one(batch):
        cut = cuts_by_id[batch[0]["cut_id"]]
        payload = {
            "cut": cut_context(cut, numbered=False)[0],
            "candidates": [_prompt_candidate(row) for row in batch],
        }

        def validate(response):
            rows = _rows_by_candidate(response, field, batch)
            return [parse_row(candidate, rows[candidate["candidate_id"]]) for candidate in batch]

        return client.chat_json(stage, prompt, payload, validate)

    return run_batches(
        _cut_batches(candidates, batch_size),
        run_one,
        lambda row: {"candidate_id": row["candidate_id"]},
        max_concurrent,
    )


def judge_candidates(
    candidates, cuts, client, prompt, stage, reason_codes, batch_size=16, max_concurrent=6
):
    """Keep or reject each candidate. A candidate the judge failed on is not kept;
    it is listed in the failures, not in the rejections."""

    def parse_row(candidate, row):
        if not isinstance(row.get("keep"), bool):
            raise ValueError(f"{candidate['candidate_id']}: keep must be true or false")
        code = str(row.get("reason_code") or "").strip()
        if not row["keep"] and code not in reason_codes:
            raise ValueError(f"{candidate['candidate_id']}: invalid reason_code {code!r}")
        return candidate, row["keep"], code, clean(row.get("reason"))

    results, failures = _run_per_cut(
        candidates, cuts, client, prompt, f"mission_{stage}_judge", "verdicts",
        parse_row, batch_size, max_concurrent,
    )
    kept, rejected = [], []
    for candidate, keep, code, reason in results:
        if keep:
            kept.append(candidate)
        else:
            rejected.append(
                {"candidate_id": candidate["candidate_id"], "stage": stage, "reason_code": code, "reason": reason}
            )
    kept.sort(key=lambda row: row["candidate_id"])
    rejected.sort(key=lambda row: row["candidate_id"])
    return kept, rejected, [{**failure, "stage": stage} for failure in failures]


def _mission(candidate, cut, name, description):
    return {
        "mission_id": candidate["candidate_id"],
        "mission_name": name,
        "description": description,
        "mission_type": "dimension",
        "super_category": cut["path"]["analytic_super_category"],
        "cut_id": cut["cut_id"],
        "scope_level": candidate.get("scope_level", cut["level"]),
        "scope_path": candidate.get("scope_path", cut["cut_id"]),
        "applicable_verticals": candidate.get("applicable_verticals", []),
        "dimensions": [
            {"dimension_id": axis["dimension_id"], "values": [row["value"] for row in axis["values"]]}
            for axis in candidate["dimensions"]
        ],
        "generation_rule": candidate["generation_rule"],
    }


def author_missions(candidates, cuts, client, prompt, batch_size=16, max_concurrent=6):
    """Write a name and description for each judged candidate."""
    cuts_by_id = {cut["cut_id"]: cut for cut in cuts}

    def parse_row(candidate, row):
        name = clean(row.get("mission_name"))
        description = clean(row.get("description"))
        if not name or not description:
            raise ValueError(f"{candidate['candidate_id']}: name and description are required")
        if not MIN_NAME_WORDS <= len(name.split()) <= MAX_NAME_WORDS:
            raise ValueError(f"{candidate['candidate_id']}: name must be {MIN_NAME_WORDS} to {MAX_NAME_WORDS} words")
        return _mission(candidate, cuts_by_id[candidate["cut_id"]], name, description)

    missions, failures = _run_per_cut(
        candidates, cuts, client, prompt, "mission_authoring", "missions",
        parse_row, batch_size, max_concurrent,
    )
    missions.sort(key=lambda row: row["mission_id"])
    failures.sort(key=lambda row: row["candidate_id"])
    return missions, [{**failure, "stage": "author"} for failure in failures]


def scope_candidates(candidates, cuts, verticals, vertical_rows, vertical_failures=()):
    """Add `applicable_verticals`, `scope_level` and `scope_path` to each candidate.

    A vertical of the candidate's cut carries the candidate when it carries
    every dimension and value of it. A vertical whose check failed counts as
    carrying it, so a failure can only widen a scope. The scope is the deepest
    taxonomy path those verticals share; with none (for example only small,
    unchecked verticals have it) the scope is the cut. Products in unchecked
    verticals (below `min_vertical_products`) are outside a narrowed scope.
    """
    cuts_by_id = {cut["cut_id"]: cut for cut in cuts}
    by_cut = defaultdict(list)
    for vertical in verticals:
        by_cut[vertical["cut_id"]].append(vertical)
    carried = {
        (row["vertical_id"], row["dimension_id"]): set(row["applicable_values"])
        for row in vertical_rows
        if row["qwen_applies"]
    }
    unknown = {(row["vertical_id"], row["dimension_id"]) for row in vertical_failures}

    def carries(vertical, axis):
        key = (vertical["vertical_id"], axis["dimension_id"])
        if key in unknown:
            return True
        values = {value["value"] if isinstance(value, dict) else value for value in axis["values"]}
        return key in carried and values <= carried[key]

    output = []
    for candidate in candidates:
        cut = cuts_by_id[candidate["cut_id"]]
        matching = [
            vertical
            for vertical in by_cut.get(candidate["cut_id"], [])
            if all(carries(vertical, axis) for axis in candidate["dimensions"])
        ]
        row = {
            **candidate,
            "applicable_verticals": sorted(v["vertical_id"] for v in matching),
            "scope_level": cut["level"],
            "scope_path": cut["cut_id"],
        }
        if matching:
            paths = [tuple(v["path"][field] for field in TAXONOMY_FIELDS) for v in matching]
            depth = 0
            while depth < len(TAXONOMY_FIELDS) and len({path[depth] for path in paths}) == 1:
                depth += 1
            row["scope_level"] = TAXONOMY_FIELDS[depth - 1]
            row["scope_path"] = "/".join(paths[0][:depth])
        output.append(row)
    return output
