#!/usr/bin/env python3
"""Generate checked-in Minutes task metadata for the C runtime.

This helper is for development only. The VM build consumes the generated
`.c/.h` files directly and does not need Python, Pydantic, or the original
Minutes Python modules.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent
MINUTES_AGENT = ROOT.parent
sys.path.insert(0, str(MINUTES_AGENT))

from tasks import TASKS  # noqa: E402

C_TASK_NAMES = ("dimension_summary", "purchase_behavior_summary")


def c_escape(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def chunks(value: str, size: int = 1800) -> list[str]:
    return [value[i : i + size] for i in range(0, len(value), size)] or [""]


def default_max_tokens(task_name: str) -> int:
    del task_name
    return 0


def prepare_name(task_name: str, cfg: dict) -> str:
    return function_name(cfg, "prepare_input") or {
        "dimension_summary": "prepare_dimension_summary",
    }.get(task_name, "")


def postprocess_name(task_name: str, cfg: dict) -> str:
    return function_name(cfg, "postprocess_output") or {
        "dimension_summary": "format_dimension_summary_output",
    }.get(task_name, "")


def function_name(cfg: dict, key: str) -> str:
    fn = cfg.get(key)
    return getattr(fn, "__name__", "") if fn else ""


def schema_json(model) -> str:
    return json.dumps(
        model.model_json_schema(),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def main() -> None:
    out = ROOT / "generated"
    out.mkdir(parents=True, exist_ok=True)
    c_tasks = [(name, TASKS[name]) for name in C_TASK_NAMES]
    (out / "tasks_generated.h").write_text(
        """#ifndef MINUTES_AGENT_GENERATED_TASKS_H
#define MINUTES_AGENT_GENERATED_TASKS_H

#include <stddef.h>

typedef struct MinutesTaskDef {
    const char *name;
    const char *endpoint;
    const char *input_model;
    const char *output_model;
    const char *response_model;
    const char *instruction;
    const char *input_schema_json;
    const char *output_schema_json;
    const char *response_schema_json;
    int max_tokens;
    int repair;
    int postprocess_retries;
    const char *prepare;
    const char *postprocess;
    const char *drop_fields_csv;
    const char *request_extra_json;
} MinutesTaskDef;

extern const MinutesTaskDef MINUTES_TASKS[];
extern const size_t MINUTES_TASK_COUNT;

#endif
"""
    )

    source: list[str] = ['#include "tasks_generated.h"\n\n']
    for i, (_name, cfg) in enumerate(c_tasks):
        output_model = cfg.get("guide_model", cfg["output_model"])
        response_model = cfg.get("response_model", cfg["output_model"])
        texts = {
            f"task_{i}_instruction": (cfg.get("instruction") or "").strip(),
            f"task_{i}_input_schema": schema_json(cfg["input_model"]),
            f"task_{i}_output_schema": schema_json(output_model),
            f"task_{i}_response_schema": schema_json(response_model),
        }
        for var, text in texts.items():
            source.append(f"static const char {var}[] =\n")
            for chunk in chunks(text):
                source.append(f"    {c_escape(chunk)}\n")
            source.append("    ;\n\n")

    source.append("const MinutesTaskDef MINUTES_TASKS[] = {\n")
    for i, (name, cfg) in enumerate(c_tasks):
        output_model = cfg.get("guide_model", cfg["output_model"])
        response_model = cfg.get("response_model", cfg["output_model"])
        drop_fields = ",".join(cfg.get("drop_fields") or [])
        request_extra = json.dumps(cfg.get("request_extra") or {}, ensure_ascii=False, separators=(",", ":"))
        source.append("    {\n")
        source.append(f"        .name = {c_escape(name)},\n")
        source.append(f"        .endpoint = {c_escape(cfg.get('endpoint') or '')},\n")
        source.append(f"        .input_model = {c_escape(cfg['input_model'].__name__)},\n")
        source.append(f"        .output_model = {c_escape(output_model.__name__)},\n")
        source.append(f"        .response_model = {c_escape(response_model.__name__)},\n")
        source.append(f"        .instruction = task_{i}_instruction,\n")
        source.append(f"        .input_schema_json = task_{i}_input_schema,\n")
        source.append(f"        .output_schema_json = task_{i}_output_schema,\n")
        source.append(f"        .response_schema_json = task_{i}_response_schema,\n")
        source.append(f"        .max_tokens = {int(cfg.get('max_output_tokens') or cfg.get('max_tokens') or default_max_tokens(name))},\n")
        source.append(f"        .repair = {int(cfg.get('repair') or 1)},\n")
        retries = cfg.get("postprocess_retries", 0)
        source.append(f"        .postprocess_retries = {int(retries)},\n")
        source.append(f"        .prepare = {c_escape(prepare_name(name, cfg))},\n")
        source.append(f"        .postprocess = {c_escape(postprocess_name(name, cfg))},\n")
        source.append(f"        .drop_fields_csv = {c_escape(drop_fields)},\n")
        source.append(f"        .request_extra_json = {c_escape(request_extra)},\n")
        source.append("    },\n")
    source.append("};\n\n")
    source.append(f"const size_t MINUTES_TASK_COUNT = {len(c_tasks)};\n")
    (out / "tasks_generated.c").write_text("".join(source))


if __name__ == "__main__":
    main()
