"""Summarize dimensions from structured LLM output."""

from functools import lru_cache
import json
from pathlib import Path

from alfred import TaskResult
from models import DimensionDescriptionsOutput, DimensionSummaryOutput


REFERENCE_PATH = Path(__file__).resolve().parent / "data" / "dimension-reference.json"


@lru_cache(maxsize=1)
def _load_reference():
    return json.loads(REFERENCE_PATH.read_text(encoding="utf-8"))


def _enrich_payload(data):
    reference = _load_reference()
    dimensions = []
    for item in data["dimensions"]:
        name, values = item["key"], item.get("value")
        entry = reference.get(name)
        enriched = {
            "dimension_name": name,
            "selected_values": values,
        }
        if entry:
            enriched["dimension_description"] = entry["description"]
            explanations = {
                value: entry.get("value_explanations", {})[value]
                for value in values or []
                if value in entry.get("value_explanations", {})
            }
            if explanations:
                enriched["selected_value_descriptions"] = explanations
        dimensions.append(enriched)
    return {"dimensions": dimensions}


def _normalize_text(text):
    return " ".join(text.split())


async def summarize_dimensions(task, data):
    payload = _enrich_payload(data)
    result = await task.do(payload)
    if isinstance(result, TaskResult):
        result = result.value
    raw = result.model_dump() if hasattr(result, "model_dump") else result
    parsed = DimensionDescriptionsOutput.model_validate(raw)
    sentences = [_normalize_text(item.description) for item in parsed.sentences]
    sentences = [text if text.endswith((".", "!", "?")) else text + "." for text in sentences]
    return DimensionSummaryOutput(summary=" ".join(sentences))
