"""`generate-missions` steps 1-3: which dimensions and values apply to each cut, then to each vertical.

1. `evaluate_cut_dimensions`: cut check.
2. `rescue_rejected_cut_dimensions`: every "no" from step 1 asked again.
3. `link_verticals`: vertical check.

Step numbers match the README.
"""

from __future__ import annotations

from collections import defaultdict

from .catalog import cited_product_ids, cut_context, prompt_sample
from .llm import run_batches
from .reference import clean, dimension_context


def _identity(item):
    cut, dimension = item
    return {"cut_id": cut["cut_id"], "dimension_id": dimension["dimension_id"]}


def _supported_values(raw_values, dimension, label):
    """Keep known values in the model's order; a list dimension needs one."""
    allowed = {row["value"] for row in dimension["values"]}
    values = []
    for value in raw_values or []:
        value = str(value).strip()
        if value in allowed and value not in values:
            values.append(value)
    if dimension["value_type"] == "list" and not values:
        raise ValueError(f"{label}: an applying list dimension needs known values")
    return values if dimension["value_type"] == "list" else []


def _parse_verdicts(response, cut, ids, dimensions):
    verdicts = response.get("verdicts")
    if not isinstance(verdicts, list):
        raise ValueError("response field 'verdicts' must be a list")
    by_id = {}
    for verdict in verdicts:
        if isinstance(verdict, dict):
            by_id.setdefault(str(verdict.get("dimension_id") or "").strip(), verdict)
    missing = [row["dimension_id"] for row in dimensions if row["dimension_id"] not in by_id]
    if missing:
        raise ValueError(f"missing verdicts for {missing}")

    records = []
    for dimension in dimensions:
        verdict = by_id[dimension["dimension_id"]]
        label = f"{cut['cut_id']}/{dimension['dimension_id']}"
        if not isinstance(verdict.get("applies"), bool):
            raise ValueError(f"{label}: applies must be true or false")
        applies = verdict["applies"]
        records.append(
            {
                "cut_id": cut["cut_id"],
                "product_count": cut["product_count"],
                "dimension_id": dimension["dimension_id"],
                "value_type": dimension["value_type"],
                "qwen_applies": applies,
                "applicable_values": (
                    _supported_values(verdict.get("applicable_values"), dimension, label)
                    if applies
                    else []
                ),
                "evidence_product_ids": (
                    cited_product_ids(verdict.get("evidence_products"), ids) if applies else []
                ),
                "reason": clean(verdict.get("reason")),
            }
        )
    return records


def evaluate_cut_dimensions(
    cuts, dimensions, client, prompt, batch_size=10, max_concurrent=6, min_cut_products=0
):
    """Ask which mission-eligible dimensions and values apply to each cut.

    Cuts below `min_cut_products` are skipped: they never produce missions.
    """
    by_super_category = defaultdict(list)
    for dimension in dimensions:
        if dimension["mission_eligible"]:
            for super_category in dimension["applicable_super_categories"]:
                by_super_category[super_category].append(dimension)

    batches = []
    for cut in cuts:
        if cut["product_count"] < min_cut_products:
            continue
        eligible = sorted(
            by_super_category.get(cut["path"]["analytic_super_category"], []),
            key=lambda row: row["dimension_id"],
        )
        for start in range(0, len(eligible), batch_size):
            batches.append([(cut, row) for row in eligible[start : start + batch_size]])

    def run_one(batch):
        cut = batch[0][0]
        batch_dimensions = [dimension for _, dimension in batch]
        context, ids = cut_context(cut, numbered=True)
        payload = {
            "cut": context,
            "dimensions": [dimension_context(row) for row in batch_dimensions],
        }
        return client.chat_json(
            "cut_dimension_applicability",
            prompt,
            payload,
            lambda response: _parse_verdicts(response, cut, ids, batch_dimensions),
        )

    records, failures = run_batches(batches, run_one, _identity, max_concurrent)
    records.sort(key=lambda row: (row["cut_id"], row["dimension_id"]))
    failures.sort(key=lambda row: (row["cut_id"], row["dimension_id"]))
    return records, failures


def _parse_rescue(response, record, ids, dimension):
    if not isinstance(response.get("could_carry"), bool):
        raise ValueError("could_carry must be true or false")
    if not response["could_carry"]:
        return {**record, "rescue_status": "confirmed_not_applicable"}
    label = f"{record['cut_id']}/{record['dimension_id']}"
    if not clean(response.get("example")):
        raise ValueError(f"{label}: could_carry needs an example product")
    return {
        **record,
        "qwen_applies": True,
        "applicable_values": _supported_values(
            response.get("applicable_values"), dimension, label
        ),
        "evidence_product_ids": cited_product_ids(response.get("evidence_products"), ids),
        "reason": clean(response.get("reason")),
        "rescue_status": "rescued",
        "rescue_example": clean(response.get("example")),
    }


def rescue_rejected_cut_dimensions(records, cuts, dimensions, client, prompt, max_concurrent=6):
    """Re-ask every negative verdict the reverse way: name one product that could carry it."""
    cuts_by_id = {cut["cut_id"]: cut for cut in cuts}
    dimensions_by_id = {row["dimension_id"]: row for row in dimensions}

    def run_one(batch):
        record = batch[0]
        cut = cuts_by_id[record["cut_id"]]
        dimension = dimensions_by_id[record["dimension_id"]]
        context, ids = cut_context(cut, numbered=True)
        payload = {
            "cut": context,
            "dimension": dimension_context(dimension),
            "first_pass_reason": record["reason"],
        }
        return [
            client.chat_json(
                "cut_dimension_rescue",
                prompt,
                payload,
                lambda response: _parse_rescue(response, record, ids, dimension),
            )
        ]

    rejected = [[row] for row in records if not row["qwen_applies"]]
    updated, failures = run_batches(
        rejected,
        run_one,
        lambda row: {"cut_id": row["cut_id"], "dimension_id": row["dimension_id"]},
        max_concurrent,
    )
    by_identity = {(row["cut_id"], row["dimension_id"]): row for row in records}
    for row in updated:
        by_identity[(row["cut_id"], row["dimension_id"])] = row
    for failure in failures:
        identity = (failure["cut_id"], failure["dimension_id"])
        by_identity[identity] = {**by_identity[identity], "rescue_status": "failed"}
    output = sorted(by_identity.values(), key=lambda row: (row["cut_id"], row["dimension_id"]))
    return output, failures


def _vertical_record(vertical, row, applies, values, evidence_ids, reason):
    return {
        "vertical_id": vertical["vertical_id"],
        "cut_id": vertical["cut_id"],
        "product_count": vertical["product_count"],
        "dimension_id": row["dimension_id"],
        "value_type": row["value_type"],
        "qwen_applies": applies,
        "applicable_values": values,
        "evidence_product_ids": evidence_ids,
        "reason": reason,
    }


def link_verticals(verticals, cut_rows, dimensions, client, prompt, batch_size=10, max_concurrent=6):
    """Which of its cut's dimensions and values each vertical carries.

    A vertical is asked only about the dimensions that apply to its cut, and
    only about the values chosen for the cut. A vertical that is itself a cut
    copies the cut's verdicts. Returns `(records, failures)`.
    """
    dimensions_by_id = {row["dimension_id"]: row for row in dimensions}
    applying = defaultdict(list)
    for row in cut_rows:
        if row["qwen_applies"]:
            applying[row["cut_id"]].append(row)

    records, batches = [], []
    for vertical in verticals:
        rows = sorted(applying.get(vertical["cut_id"], []), key=lambda row: row["dimension_id"])
        if vertical["vertical_id"] == vertical["cut_id"]:
            records += [
                _vertical_record(
                    vertical, row, True, row["applicable_values"], row["evidence_product_ids"], "The vertical is its cut."
                )
                for row in rows
            ]
            continue
        asked = []
        for row in rows:
            dimension = dimensions_by_id[row["dimension_id"]]
            chosen = set(row["applicable_values"])
            asked.append({**dimension, "values": [v for v in dimension["values"] if v["value"] in chosen]})
        for start in range(0, len(asked), batch_size):
            batches.append([(vertical, dimension) for dimension in asked[start : start + batch_size]])

    def run_one(batch):
        vertical = batch[0][0]
        batch_dimensions = [dimension for _, dimension in batch]
        sample, ids = prompt_sample(vertical["sample_products"], numbered=True)
        payload = {
            "vertical": {
                "vertical_id": vertical["vertical_id"],
                "cut_id": vertical["cut_id"],
                "product_count": vertical["product_count"],
                "sample_products": sample,
            },
            "dimensions": [dimension_context(row) for row in batch_dimensions],
        }
        as_cut = {"cut_id": vertical["vertical_id"], "product_count": vertical["product_count"]}

        def validate(response):
            return [
                _vertical_record(
                    vertical, row, row["qwen_applies"], row["applicable_values"],
                    row["evidence_product_ids"], row["reason"],
                )
                for row in _parse_verdicts(response, as_cut, ids, batch_dimensions)
            ]

        return client.chat_json("vertical_dimension_link", prompt, payload, validate)

    found, failures = run_batches(
        batches,
        run_one,
        lambda item: {"vertical_id": item[0]["vertical_id"], "dimension_id": item[1]["dimension_id"]},
        max_concurrent,
    )
    records += found
    records.sort(key=lambda row: (row["vertical_id"], row["dimension_id"]))
    failures.sort(key=lambda row: (row["vertical_id"], row["dimension_id"]))
    return records, failures
