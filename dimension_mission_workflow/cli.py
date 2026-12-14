"""Command line: three commands, each writing the file the next one reads.

Inputs live in `inputs/`: `catalog.csv` (the product catalog), `config.json`
(Qwen, sampling, limits), `mission_cuts.json` (the hand-picked mission cuts)
and `dimensions.json` (current dimensions).
Outputs go to the run folder (default `outputs/`), one sub-folder per stage;
see `outputs/README.md`. You may edit any output before running the next step.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path

from .applicability import evaluate_cut_dimensions, link_verticals, rescue_rejected_cut_dimensions
from .catalog import build_catalog_artifacts
from .dimensions import discover_dimensions, merge_dimensions
from .io import read_json, read_jsonl, write_json, write_jsonl
from .llm import QwenClient
from .missions import (
    SHOPPER_REASON_CODES,
    STRICT_REASON_CODES,
    author_missions,
    generate_candidates,
    judge_candidates,
    scope_candidates,
)
from .reference import load_dimensions, write_dimensions


PACKAGE = Path(__file__).resolve().parent
PROMPTS = PACKAGE / "prompts"
INPUTS = PACKAGE / "inputs"
OUTPUTS = PACKAGE / "outputs"

# Which stage folder each output file lives in.
STAGE_FOLDERS = {
    "catalog_prep": (
        "super_category_profiles.jsonl",
        "mission_cut_registry.json",
        "vertical_registry.json",
        "catalog_profile_report.json",
        "catalog_profile_exclusions.jsonl",
    ),
    "dimensions": (
        "dimensions.json",
        "dimension_evidence.jsonl",
        "dimension_discovery_failures.jsonl",
    ),
    "missions": (
        "cut_dimensions.jsonl",
        "cut_dimension_rejections.jsonl",
        "cut_dimension_failures.jsonl",
        "vertical_dimensions.jsonl",
        "vertical_dimension_failures.jsonl",
        "mission_candidates.jsonl",
        "mission_rejections.jsonl",
        "mission_failures.jsonl",
        "missions.jsonl",
    ),
}
FOLDER_OF = {name: folder for folder, names in STAGE_FOLDERS.items() for name in names}


def _out(run_dir, name):
    return run_dir / FOLDER_OF[name] / name


def _prompt(name):
    return (PROMPTS / name).read_text(encoding="utf-8")


def _client(config, run_dir):
    return QwenClient(config["qwen"], run_dir / "cache")


def _concurrency(config):
    return int(config["qwen"].get("max_concurrent", 6))


def _print(report):
    print(json.dumps(report, indent=2))


def _seed(value):
    if value == "random":
        return value
    try:
        return str(int(value))
    except ValueError:
        raise argparse.ArgumentTypeError("use a whole number or 'random'") from None


def run_profile_catalog(args):
    config = read_json(args.config)
    # A relative catalog path is relative to the config file (inputs/catalog.csv).
    catalog_path = args.catalog or args.config.parent / config["catalog"]["path"]
    settings = dict(config["catalog"])
    if args.seed == "random":
        settings["sample_seed"] = random.randrange(1, 1_000_000)
    elif args.seed is not None:
        settings["sample_seed"] = int(args.seed)
    cut_paths = read_json(args.config.parent / settings["mission_cuts_file"])["cuts"]
    profiles, cuts, verticals, report, exclusions = build_catalog_artifacts(catalog_path, settings, cut_paths)
    write_jsonl(profiles, _out(args.run_dir, "super_category_profiles.jsonl"))
    write_json(cuts, _out(args.run_dir, "mission_cut_registry.json"))
    write_json(verticals, _out(args.run_dir, "vertical_registry.json"))
    write_json(report, _out(args.run_dir, "catalog_profile_report.json"))
    write_jsonl(exclusions, _out(args.run_dir, "catalog_profile_exclusions.jsonl"))
    _print(report)


def _only(rows, names, super_category_of):
    """Keep the rows of the chosen supercategories (all when none are chosen)."""
    if not names:
        return rows
    available = sorted({super_category_of(row) for row in rows})
    unknown = sorted(set(names) - set(available))
    if unknown:
        raise SystemExit(f"unknown supercategories {unknown}; available: {', '.join(available)}")
    return [row for row in rows if super_category_of(row) in names]


def run_discover_dimensions(args):
    config = read_json(args.config)
    profiles = _only(
        read_jsonl(_out(args.run_dir, "super_category_profiles.jsonl")),
        args.super_category,
        lambda row: row["super_category"],
    )
    existing = load_dimensions(args.dimensions) if args.only_missing else None
    suggestions, failures, trimmed = discover_dimensions(
        profiles,
        _client(config, args.run_dir),
        _prompt("dimension_discovery.md"),
        _concurrency(config),
        existing,
        config["qwen"].get("max_input_chars"),
    )
    dimensions = merge_dimensions(suggestions, existing)
    write_dimensions(dimensions, _out(args.run_dir, "dimensions.json"))
    write_jsonl(
        [{key: value for key, value in row.items() if key != "dimension"} for row in suggestions],
        _out(args.run_dir, "dimension_evidence.jsonl"),
    )
    write_jsonl(failures, _out(args.run_dir, "dimension_discovery_failures.jsonl"))
    known = {row["dimension_id"] for row in existing or []}
    _print(
        {
            "mode": "only_missing" if existing is not None else "from_scratch",
            "super_categories": len(profiles),
            "dimensions_written": len(dimensions),
            "new_dimensions": len({row["dimension_id"] for row in suggestions} - known),
            "known_dimensions_with_new_values": len(
                {row["dimension_id"] for row in suggestions if row["dimension_id"] in known and row["new_values"]}
            ),
            "failed_super_categories": len(failures),
            "sample_products_left_out_to_fit_prompt": trimmed,
            "output": str(_out(args.run_dir, "dimensions.json")),
        }
    )


def run_generate_missions(args):
    """Which dimensions fit each product group, then missions from them."""
    config = read_json(args.config)
    run_dir = args.run_dir
    cuts = _only(
        read_json(_out(run_dir, "mission_cut_registry.json")),
        args.super_category,
        lambda cut: cut["path"]["analytic_super_category"],
    )
    kept = {cut["cut_id"] for cut in cuts}
    verticals = [row for row in read_json(_out(run_dir, "vertical_registry.json")) if row["cut_id"] in kept]
    dimensions = load_dimensions(args.dimensions)
    client = _client(config, run_dir)

    # 1. Which dimensions and values fit each product group (cut).
    settings = config["cut_dimension_applicability"]
    rows, failures = evaluate_cut_dimensions(
        cuts,
        dimensions,
        client,
        _prompt("cut_dimension_applicability.md"),
        int(settings.get("batch_size", 10)),
        _concurrency(config),
        int(settings.get("min_cut_products", 0)),
    )
    rows, rescue_failures = rescue_rejected_cut_dimensions(
        rows, cuts, dimensions, client, _prompt("cut_dimension_rescue.md"), _concurrency(config)
    )
    applies = [row for row in rows if row["qwen_applies"]]
    write_jsonl(applies, _out(run_dir, "cut_dimensions.jsonl"))
    write_jsonl([row for row in rows if not row["qwen_applies"]], _out(run_dir, "cut_dimension_rejections.jsonl"))
    write_jsonl(failures + rescue_failures, _out(run_dir, "cut_dimension_failures.jsonl"))

    # 2. Which of those dimensions and values each vertical of the cut carries.
    vertical_rows, vertical_failures = link_verticals(
        verticals, applies, dimensions, client, _prompt("vertical_dimension_link.md"),
        int(settings.get("batch_size", 10)), _concurrency(config),
    )
    write_jsonl(vertical_rows, _out(run_dir, "vertical_dimensions.jsonl"))
    write_jsonl(vertical_failures, _out(run_dir, "vertical_dimension_failures.jsonl"))

    # 3. List candidates and their scope, judge them twice, name the survivors.
    settings = config["mission_generation"]
    batch_size = int(settings.get("batch_size", 16))
    candidates, counts = generate_candidates(cuts, applies, dimensions, settings)
    candidates = scope_candidates(candidates, cuts, verticals, vertical_rows, vertical_failures)
    write_jsonl(candidates, _out(run_dir, "mission_candidates.jsonl"))
    strict, strict_rejected, strict_failures = judge_candidates(
        candidates, cuts, client, _prompt("strict_mission_judge.md"), "strict",
        STRICT_REASON_CODES, batch_size, _concurrency(config),
    )
    shopper, shopper_rejected, shopper_failures = judge_candidates(
        strict, cuts, client, _prompt("shopper_value_judge.md"), "shopper_value",
        SHOPPER_REASON_CODES, batch_size, _concurrency(config),
    )
    missions, author_failures = author_missions(
        shopper, cuts, client, _prompt("mission_author.md"), batch_size, _concurrency(config)
    )
    write_jsonl(strict_rejected + shopper_rejected, _out(run_dir, "mission_rejections.jsonl"))
    write_jsonl(
        strict_failures + shopper_failures + author_failures, _out(run_dir, "mission_failures.jsonl")
    )
    write_jsonl(missions, _out(run_dir, "missions.jsonl"))
    _print(
        {
            "product_groups": len(cuts),
            "dimensions_that_fit": len(applies),
            "rescued": sum(row.get("rescue_status") == "rescued" for row in rows),
            "verticals_checked": len({row["vertical_id"] for row in vertical_rows}),
            "vertical_dimension_links": sum(row["qwen_applies"] for row in vertical_rows),
            "candidates": len(candidates),
            "single_value_candidates": counts["singles"],
            "pair_candidates": counts["pairs"],
            "kept_by_strict_judge": len(strict),
            "kept_by_shopper_judge": len(shopper),
            "missions": len(missions),
            "missions_by_scope_level": dict(Counter(row["scope_level"] for row in missions).most_common()),
            "failed_llm_calls": len(failures) + len(rescue_failures) + len(vertical_failures) + len(strict_failures)
            + len(shopper_failures) + len(author_failures),
            "output": str(_out(run_dir, "missions.jsonl")),
        }
    )


def parser():
    root = argparse.ArgumentParser(description="Suggest dimensions and missions from the catalog.")
    sub = root.add_subparsers(dest="command", required=True)

    def command(name, func, help_text, dimensions=False):
        sub_parser = sub.add_parser(name, help=help_text)
        sub_parser.add_argument(
            "--run-dir", type=Path, default=OUTPUTS, help="Where outputs go (default: outputs/)."
        )
        sub_parser.add_argument("--config", type=Path, default=INPUTS / "config.json")
        if dimensions:
            sub_parser.add_argument(
                "--dimensions",
                type=Path,
                default=INPUTS / "dimensions.json",
                help="Dimensions file to use (default: inputs/dimensions.json).",
            )
            sub_parser.add_argument(
                "--super-category",
                action="append",
                metavar="NAME",
                help="Run only this supercategory (e.g. Grooming); repeat for more.",
            )
        sub_parser.set_defaults(func=func)
        return sub_parser

    profile = command("profile-catalog", run_profile_catalog, "Catalog prep: group the catalog, pick examples.")
    profile.add_argument("--catalog", type=Path, help="Catalog CSV (default: inputs/catalog.csv).")
    profile.add_argument(
        "--seed",
        type=_seed,
        help="Pick a different set of example products: a number, or 'random' for a new one each run "
        "(default: catalog.sample_seed in config). The seed used is saved in catalog_profile_report.json.",
    )
    discover = command(
        "discover-dimensions", run_discover_dimensions, "The LLM suggests dimensions per supercategory.",
        dimensions=True,
    )
    discover.add_argument(
        "--only-missing",
        action="store_true",
        help="Suggest only what --dimensions lacks, and write it plus the new ones.",
    )
    command(
        "generate-missions", run_generate_missions,
        "LLM judges link dimensions to cuts and verticals, then candidates are listed, judged and named.",
        dimensions=True,
    )
    return root


def main():
    args = parser().parse_args()
    args.run_dir.mkdir(parents=True, exist_ok=True)
    args.func(args)


if __name__ == "__main__":
    main()
