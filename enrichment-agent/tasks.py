"""Product enrichment tasks: the LLM calls of the enrichment workflow.

Each function takes the shared ``QwenClient`` and the validated request, and
returns the response. The deterministic steps (crawl search and page fetch,
value map, qualification rule, merge, explore score, embeddings) run in
minutes-inference ``lib/enrichment-util``.

Ported from minutes-catalog-intel (``crawl/``, ``v2/pipeline``, and the v2
modules that they import). Prompts, guides, checks, and retries are unchanged.
"""

import asyncio
import json
import re
from copy import deepcopy
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match
from pydantic import RootModel, model_validator

from llm import QwenClient
from prompts import (
    CRAWL_PASSAGE_SUMMARY,
    CRAWL_PRODUCT_FILL,
    CRAWL_SEARCH_PLAN,
    DIMENSION_VALUE_MAPPING,
    MISSION_MEMBERSHIP,
    PRODUCT_DIMENSION_DESCRIPTION,
)
from recheck import review_product
from schemas import (
    Decision,
    Decisions,
    DimensionDescriptionsOutput,
    ProductDimensionDescriptionOutput,
    ValueMapping,
    ValueMappings,
)

PRODUCT_REFERENCE_PATH = Path(__file__).resolve().parent / "data" / "product-dimension-reference.json"
VALUE_MAPPING_ATTEMPTS = 3
MISSION_ATTEMPTS = 4
MAX_DESCRIPTION_VALUES = 64

# Output token limits, as in the catalog builds.
CRAWL_MAX_TOKENS = 4096
REVIEW_MAX_TOKENS = 5000
DESCRIPTION_MAX_TOKENS = 2000

# Claim-strength rules for value mapping.
NUTRITION_CLAIM_DIMENSION = "nutritional_claims"
CLEAN_INGREDIENT_DIMENSION = "label_indicating_free_from_which_unhealthy_ingredient"


# ---------- Crawl ----------

def schema_guide(schema: dict | None, name: str = "enrichment_response") -> type[RootModel]:
    """Inputs: a JSON Schema (or None for any object). Outputs: a guide class.

    ``QwenClient.complete`` sends `model_json_schema()` as the response format and
    repairs the output when `model_validate_json` fails. The guide validates the
    object with jsonschema, so a run-time schema works the same as a Pydantic model.
    """
    target = deepcopy(schema) if schema is not None else {"type": "object"}
    validator = Draft202012Validator(target)

    class Guide(RootModel[dict[str, Any]]):
        @classmethod
        def model_json_schema(cls, *args: Any, **kwargs: Any) -> dict:
            return deepcopy(target)

        @model_validator(mode="after")
        def _check_schema(self) -> "Guide":
            error = best_match(validator.iter_errors(self.root))
            if error is not None:
                path = "/".join(map(str, error.absolute_path)) or "root"
                raise ValueError(f"{path}: {error.message}")
            return self

    Guide.__name__ = name
    return Guide


def _object_schema(**properties: dict) -> dict:
    return {
        "type": "object", "properties": properties,
        "required": list(properties), "additionalProperties": False,
    }


async def _complete(llm: QwenClient, instruction: str, payload: dict, response_schema: dict) -> dict:
    result = await llm.complete(instruction, schema_guide(response_schema), json.dumps(payload, ensure_ascii=False),
                                max_tokens=CRAWL_MAX_TOKENS)
    return result.root


async def crawl_search_plan(llm: QwenClient, data):
    """Outputs: {"queries": [...]}, up to max_queries search strings."""
    schema = _object_schema(queries={
        "type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 600},
        "minItems": 1, "maxItems": data["max_queries"],
    })
    payload = {"product": data["product"], "fields": data["fields"], "max_queries": data["max_queries"]}
    return await _complete(llm, CRAWL_SEARCH_PLAN, payload, schema)


async def crawl_passage_summary(llm: QwenClient, data):
    """Outputs: {"highlights": [{"passage_id", "quote"}]}, at most ten."""
    highlight = _object_schema(passage_id={"type": "string"}, quote={"type": "string"})
    schema = _object_schema(highlights={"type": "array", "items": highlight, "maxItems": 10})
    payload = {"product": data["product"], "fields": data["fields"], "passages": data["passages"]}
    return await _complete(llm, CRAWL_PASSAGE_SUMMARY, payload, schema)


async def crawl_product_fill(llm: QwenClient, data):
    """Outputs: {"data": {...} | null, "citations": {...}}. ``data`` follows the
    super-category crawl schema."""
    schema = data["target_schema"]
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError("Expected a JSON Schema with type object")
    Draft202012Validator.check_schema(schema)
    citation = _object_schema(passage_id={"type": "string"}, quote={"type": "string"})
    response_schema = _object_schema(
        data={"type": ["object", "null"]},
        citations={"type": "object", "additionalProperties": {"type": "array", "items": citation}},
    )
    # Catalog schemas use root $defs references. Preserve that scope in the response envelope.
    data_schema = dict(schema)
    if "$defs" in data_schema:
        response_schema["$defs"] = data_schema.pop("$defs")
    response_schema["properties"]["data"] = {"anyOf": [data_schema, {"type": "null"}]}
    payload = {
        "product": data["product"],
        "schema": schema,
        "context": data["context"],
        **({"catalog_context": data["catalog_context"]} if data.get("catalog_context") else {}),
    }
    return await _complete(llm, CRAWL_PRODUCT_FILL, payload, response_schema)


# ---------- Dimension values ----------

def _canonical(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def validate_mappings(raw_values: list[str], allowed: set[str], payload: dict[str, Any],
                      dimension: str | None = None) -> dict[str, str | None]:
    """Inputs: raw values, approved values, and the model JSON. Outputs: checked
    raw-to-value mappings (None when no approved value has the same meaning)."""
    rows = payload.get("mappings")
    if not isinstance(rows, list):
        raise ValueError("Qwen response has no mappings list")
    expected = set(raw_values)
    output = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("raw_value") not in expected or row["raw_value"] in output:
            raise ValueError("Qwen returned an unknown or duplicate raw value")
        value = row.get("mapped_value")
        if value is None:
            output[row["raw_value"]] = None
            continue
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Qwen returned an empty mapping")
        if value not in allowed:
            raise ValueError("Qwen selected a value outside the supplied approved set")
        raw_key = _canonical(row["raw_value"])
        if dimension == NUTRITION_CLAIM_DIMENSION and value in {"high_fibre", "high_protein"}:
            protected = {
                "high_fibre": {"sourceoffibre", "sourceoffiber", "sourceofdietaryfibre",
                               "sourceofdietaryfiber", "goodsourceoffibre", "goodsourceoffiber"},
                "high_protein": {"sourceofprotein", "goodsourceofprotein", "naturalsourceofprotein"},
            }
            generic_or_benefit = {
                "protein", "containsprotein", "fibre", "fiber", "containsfibre", "containsfiber",
                "plantbasedprotein", "musclesupport", "musclegain", "musclegrowth", "musclerecovery",
                "supportdigestion", "supportregularity",
            }
            if raw_key in protected[value] or raw_key in generic_or_benefit:
                raise ValueError(f"Claim-strength rule blocks {row['raw_value']!r} -> {value!r}")
        if (dimension == CLEAN_INGREDIENT_DIMENSION and raw_key in {"noaddedpreservative", "noaddedpreservatives"}
                and value == "no_preservatives"):
            raise ValueError("Claim-strength rule blocks no_added_preservatives -> no_preservatives")
        output[row["raw_value"]] = value.strip()
    if set(output) != expected:
        raise ValueError("Qwen omitted one or more supplied raw values")
    return output


async def map_dimension_values(llm: QwenClient, data):
    """Outputs: one mapping for each raw value, in request order. Raises after
    three invalid answers; the caller then keeps the raw values."""
    raw_values = data["raw_values"]
    payload = json.dumps({"super_category": data["super_category"], "dimension": data["dimension"],
                          "raw_values": raw_values, "approved_mission_values": data["approved_mission_values"],
                          "product_examples": data["product_examples"]}, ensure_ascii=False)
    error: Exception | None = None
    for attempt in range(VALUE_MAPPING_ATTEMPTS):
        try:
            result = await llm.complete(DIMENSION_VALUE_MAPPING, ValueMappings, payload,
                                        max_tokens=REVIEW_MAX_TOKENS)
            checked = validate_mappings(raw_values, set(data["approved_mission_values"]), result.model_dump(),
                                        dimension=data["dimension"])
            return ValueMappings(mappings=[ValueMapping(raw_value=raw, mapped_value=checked[raw])
                                           for raw in dict.fromkeys(raw_values)])
        except Exception as exc:
            error = exc
            if attempt + 1 < VALUE_MAPPING_ATTEMPTS:
                await asyncio.sleep(1 + attempt)
    raise ValueError(f"Value mapping failed after {VALUE_MAPPING_ATTEMPTS} attempts: {error}")


# ---------- Dimension recheck ----------

async def recheck_dimensions(llm: QwenClient, data):
    """Outputs: the review answers by question key (see ``recheck``)."""
    async def ask(instruction, guide, payload):
        return await llm.complete(instruction, guide, payload, max_tokens=REVIEW_MAX_TOKENS)

    return await review_product(ask, data["product"], data["questions"])


# ---------- Missions ----------

def _checked_decisions(candidate_ids: list[str], response: Decisions) -> list[Decision]:
    items = response.decisions
    if len(items) != len(candidate_ids) or {d.mission_id for d in items} != set(candidate_ids):
        raise ValueError("Missing, duplicate, or unexpected mission ID")
    return [Decision(mission_id=d.mission_id, include=d.include, reason=d.reason.strip()) for d in items]


async def decide_missions(llm: QwenClient, data):
    """Outputs: one decision for every candidate mission. A group that fails is
    asked again one mission at a time."""
    async def ask(one: dict[str, Any]) -> list[Decision] | None:
        for attempt in range(MISSION_ATTEMPTS):
            try:
                response = await llm.complete(MISSION_MEMBERSHIP, Decisions, json.dumps(one, ensure_ascii=False),
                                              max_tokens=REVIEW_MAX_TOKENS)
                return _checked_decisions([m["mission_id"] for m in one["candidate_missions"]], response)
            except Exception:
                await asyncio.sleep(1 + attempt)
        return None

    payload = {"product": data["product"], "candidate_missions": data["candidate_missions"]}
    decisions = await ask(payload)
    if decisions is not None:
        return Decisions(decisions=decisions)
    if len(payload["candidate_missions"]) == 1:
        raise RuntimeError(f"Mission decision failed: {payload['candidate_missions'][0]['mission_id']}")
    parts = await asyncio.gather(*(ask({**payload, "candidate_missions": [m]}) for m in payload["candidate_missions"]))
    if any(part is None for part in parts):
        raise RuntimeError("Mission decision failed after single-mission retries")
    return Decisions(decisions=[decision for part in parts for decision in part])


# ---------- Dimension description ----------

@lru_cache(maxsize=1)
def _product_reference() -> dict[str, Any]:
    return json.loads(PRODUCT_REFERENCE_PATH.read_text(encoding="utf-8"))


def _description_payload(dimensions: list[dict[str, Any]]) -> dict[str, Any]:
    """One prompt item for each selected value. The dimension ID is the reference name."""
    reference = _product_reference()
    items, unknown_names = [], []
    for item in dimensions:
        name = item["dimension_id"].strip()
        entry = reference.get(name) or {}
        description = item.get("dimension_description") or entry.get("description")
        explanations = entry.get("value_explanations", {})
        for value in item["values"]:
            if value is None or not str(value).strip():
                continue
            payload_item = {"input_index": len(items), "dimension_name": name, "selected_value": str(value)}
            if description:
                payload_item["dimension_description"] = description
            explanation = explanations.get(str(value)) if isinstance(explanations, dict) else None
            if explanation:
                payload_item["selected_value_description"] = explanation
            elif not description and name not in unknown_names:
                unknown_names.append(name)
            items.append(payload_item)
    return {"dimensions": items, "unknown_dimension_names": unknown_names}


def _one_sentence(text: str) -> str:
    description = " ".join(text.split())
    if not description:
        raise ValueError("A sentence is empty")
    if re.search(r"[.!?]\s+[A-Z]", description.rstrip(".!?")):
        raise ValueError("A sentence contains more than one sentence")
    return description if description.endswith((".", "!", "?")) else description + "."


async def describe_product_dimensions(llm: QwenClient, data):
    """Outputs: {"description": "..."}, one to four sentences that cover every
    selected value in order. A failed grouped answer is retried one value at a time."""
    async def describe(one: dict[str, Any]) -> DimensionDescriptionsOutput:
        return await llm.complete(PRODUCT_DIMENSION_DESCRIPTION, DimensionDescriptionsOutput, one,
                                  max_tokens=DESCRIPTION_MAX_TOKENS)

    payload = _description_payload(data["dimensions"])
    expected = list(range(len(payload["dimensions"])))
    if not expected:
        return ProductDimensionDescriptionOutput(description="")
    if len(expected) > MAX_DESCRIPTION_VALUES:
        raise ValueError(f"A product has {len(expected)} dimension values; maximum is {MAX_DESCRIPTION_VALUES}")
    max_sentences = min(4, len(expected))

    for attempt in range(2):
        try:
            parsed = await describe(payload)
            if len(parsed.sentences) > max_sentences:
                raise ValueError(f"Use at most {max_sentences} sentences for this request")
            indices = [index for sentence in parsed.sentences for index in sentence.input_indices]
            if indices != expected:
                raise ValueError(f"Expected indices {expected}, received {indices}")
            text = " ".join(_one_sentence(sentence.description) for sentence in parsed.sentences)
            return ProductDimensionDescriptionOutput(description=text)
        except (ValueError, TypeError) as exc:
            if attempt:
                break
            payload = {
                **payload,
                "coverage_correction": (
                    f"The previous output was invalid: {exc}. Return every input_index from 0 to "
                    f"{len(expected) - 1} exactly once across 1 to {max_sentences} sentences. "
                    "Each sentence must list the input_indices it covers. Preserve every broader "
                    "dimension concept and explain every named selected value."
                ),
            }
    # A long grouped response can omit its last item. Retry those items one at
    # a time so each selected value still gets a description.
    sentences = []
    for item in payload["dimensions"]:
        single = {
            "dimensions": [{**item, "input_index": 0}],
            "unknown_dimension_names": ([item["dimension_name"]]
                                        if item["dimension_name"] in payload["unknown_dimension_names"] else []),
        }
        error: Exception | None = None
        for _ in range(2):
            try:
                parsed = await describe(single)
                if len(parsed.sentences) != 1 or parsed.sentences[0].input_indices != [0]:
                    raise ValueError("Single-value response did not cover input index 0")
                sentences.append(_one_sentence(parsed.sentences[0].description))
                break
            except (ValueError, TypeError) as exc:
                error = exc
        else:
            raise ValueError(f"Single-value description failed: {error}")
    return ProductDimensionDescriptionOutput(description=" ".join(sentences))
