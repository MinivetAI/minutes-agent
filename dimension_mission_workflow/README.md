# Dimension and mission workflow

> **Initial step.** This module produces a *first cut* of dimensions per
> supercategory and of dimension-based missions, from the product catalog,
> using LLM judges (Qwen). Its outputs are drafts. Reviewing them, mapping
> products to missions, product counts and scoring happen after this module.

## Setup

- Python 3.9 or newer. Only the standard library is used; nothing to install.
  The commands below use the repository's `.venv`; any `python3` works.
- Copy the product catalog export to `inputs/catalog.csv` (not in git, too
  large). One row per product. Required columns: `product_id`,
  `product_title`, `analytic_super_category`, `analytic_category`,
  `analytic_sub_category`, `analytic_vertical`. Optional: `brand`, and the
  columns listed in `catalog.product_fields` in `config.json`.
- Fill in the LLM endpoint in `inputs/config.json` before running the LLM
  commands; do not commit it:
  - `qwen.endpoint`: an OpenAI-compatible `/chat/completions` URL;
  - `qwen.model`: the model name the endpoint serves;
  - `qwen.api_key_env`: name of an environment variable holding the API key,
    if the endpoint needs one; extra request headers go in `qwen.headers`.

  `profile-catalog` needs no endpoint.

## Commands

Run from the repository root.

| Command | What it does | LLM | Reads | Writes |
| --- | --- | --- | --- | --- |
| `profile-catalog` | Counts the catalog, picks example products, builds cuts and verticals | no | `inputs/catalog.csv`, `inputs/mission_cuts.json` | `outputs/catalog_prep/` |
| `discover-dimensions` | Suggests dimensions per supercategory | yes | `catalog_prep/super_category_profiles.jsonl` | **`outputs/dimensions/dimensions.json`** |
| `generate-missions` | Links dimensions to cuts and verticals, lists mission candidates, judges and names them | yes | `catalog_prep/mission_cut_registry.json`, `catalog_prep/vertical_registry.json`, a dimensions file | **`outputs/missions/missions.jsonl`** |

```bash
.venv/bin/python -m dimension_mission_workflow profile-catalog
.venv/bin/python -m dimension_mission_workflow discover-dimensions
.venv/bin/python -m dimension_mission_workflow generate-missions
```

Each command writes the file the next one reads. Files can be edited between
commands. [outputs/README.md](outputs/README.md) lists every output file.

### Options

| Option | Commands | Effect |
| --- | --- | --- |
| `--super-category NAME` | discover-dimensions, generate-missions | Run one supercategory; repeat for more |
| `--only-missing` | discover-dimensions | Start from `--dimensions` and suggest only what is missing: new dimensions, existing dimensions that also fit, new values for existing dimensions |
| `--dimensions FILE` | discover-dimensions, generate-missions | Dimensions file to use (default `inputs/dimensions.json`). Pass `outputs/dimensions/dimensions.json` to build missions from a `discover-dimensions` result |
| `--seed N` / `--seed random` | profile-catalog | Pick a different set of example products; the seed used is saved in `catalog_profile_report.json` |
| `--catalog FILE` | profile-catalog | Catalog other than `inputs/catalog.csv` |
| `--run-dir DIR` | all | Output folder (default `outputs/`) |
| `--config FILE` | all | Config file (default `inputs/config.json`) |

## Inputs (`inputs/`)

| File | Edited by | What it is |
| --- | --- | --- |
| `catalog.csv` | copied in | The product catalog export; required columns under Setup. Not in git (too large) |
| `mission_cuts.json` | **hand** | The cuts missions are made for (see below) |
| `dimensions.json` | hand, or replaced by a `discover-dimensions` result | The dimension list used to build missions |
| `config.json` | hand | Qwen endpoint and model, sample sizes, catalog fields shown to the LLM, excluded paths, thresholds, batch sizes |
| `missions.jsonl` | reference only | The published mission list, with each mission's dimensions and values. No command reads it; use it to compare new output against what was approved |

### Mission cuts (manual)

A **cut** is a product group missions are made for, e.g.
`Grooming/Grooming/FaceCare`. Cuts exist so the LLM judges which dimensions
fit a coherent group of products: a supercategory is too broad (vitamin C fits
face care, not toothpaste) and single verticals would repeat the same mission
per product type.

- `mission_cuts.json` lists cuts as taxonomy paths of any depth. No cut is
  created automatically.
- A product belongs to the **deepest** path that matches it, so cuts never
  overlap. `HealthCare` plus `HealthCare/HealthAndNutrition` means
  HealthAndNutrition is one cut and `HealthCare` holds the rest.
- A product no path matches gets no missions. After a catalog change or a new
  category, check `catalog_profile_report.json`:
  `products_without_a_cut_by_super_category` and `cut_paths_without_products`.
- Cuts with fewer than `min_cut_products` (20) products get no missions.

## What each step does and why

### `profile-catalog` (no LLM)

- **Example products.** Up to 1,000 per supercategory and 200 per cut or
  vertical. On each shelf a title is kept once (numbers and punctuation
  ignored, so size and colour variants count once), brands take turns, then
  shelves take turns. *Why:* the LLM sees as many different products as fit
  in one prompt.
- **Catalog fields.** Each example carries the fields in
  `catalog.product_fields` (`type`, `ideal_for`, `key_spec`, `material`, ...)
  when the product has a value the title does not already contain as whole
  words. *Why:* these fields hold facts (product type, age, claims) that
  titles often leave out.
- **Excluded products.** Left out of every step and listed, with the reason, in
  `catalog_profile_exclusions.jsonl`:
  - a missing taxonomy level (empty, `NA`, `null`, ...). *Why:* the product
    cannot be placed in a cut or vertical;
  - a path in `catalog.excluded_paths`, written like a cut path:
    `"PaanCorner"` skips the whole supercategory,
    `"Grooming/Grooming/FaceCare"` skips one sub-category. *Why:* some ranges
    should get no dimensions or missions; leaving them out of
    `mission_cuts.json` alone still gives them a supercategory profile.
    `products_by_excluded_path` in the report shows 0 for a path that matches
    nothing.
- **Cuts** from `mission_cuts.json`, and **verticals**: every vertical inside a
  cut with at least `min_vertical_products` (20) products.
- The pick is deterministic for a given seed, so reruns reuse cached LLM
  answers.

### `discover-dimensions`

One LLM call per supercategory (in parallel) with its example products.

- Without `--only-missing`: suggest the dimensions the supercategory needs.
- With `--only-missing`: the LLM sees the existing dimensions with their values
  and returns only new dimensions, existing dimensions that also fit here, and
  new values for existing dimensions.
- Every suggestion must cite example products that show it; invalid
  suggestions are dropped and listed in the failures file.
- Suggestions are merged into one list in the format of
  `inputs/dimensions.json`: one row per dimension, supercategories and values
  combined, first definition kept.
- If a prompt exceeds `qwen.max_input_chars`, the last products of the fullest
  shelves are left out for that call; the run report shows how many.

### `generate-missions`

| # | Step | Who | What and why |
| --- | --- | --- | --- |
| 1 | Cut check | LLM judge | For each cut: which dimensions and values could real products here carry? Judges possibility, not frequency, because the sample is incomplete |
| 2 | Rescue | LLM judge | Every "no" from step 1 is asked again the other way round: name one real product in the cut that carries it. Catches false "no"s |
| 3 | Vertical check | LLM judge | For each vertical: which of its cut's passing dimensions and values do its products carry? Only what passed for the cut is asked |
| 4 | Candidates | code | Every passing value alone, plus capped pairs of two dimensions (both must hold). Each candidate gets its **scope**: the deepest taxonomy path shared by the verticals that carry all its values |
| 5 | Strict judge | LLM judge | Is the candidate possible, fitting, consistent, a real intent, not the shelf default, not misleading? |
| 6 | Shopper-value judge | LLM judge | Would a shopper open this row on purpose, and is it better than the category page? |
| 7 | Naming | LLM | 2 to 6 word name and 2 to 3 sentence description, for survivors only |

Scope rules (step 4):

- Vitamin C carried by FaceSerum and FaceWash, both in FaceCare → scope
  `Grooming/Grooming/FaceCare` (sub-category).
- Carried by one vertical only → that vertical.
- Carried by no checked vertical → the cut.
- A vertical whose check failed counts as carrying it, so a failure can only
  widen a scope.
- Products in verticals below `min_vertical_products` are not checked and fall
  outside a narrowed scope.

## Prompts (`prompts/`)

| Prompt | Step | Decides | Returns |
| --- | --- | --- | --- |
| `dimension_discovery.md` | discover-dimensions | Which dimensions (and values) shoppers could browse by in one supercategory | dimensions with definition, values, reason, cited products |
| `cut_dimension_applicability.md` | 1 | Which dimensions and values fit one cut | per dimension: applies, values worth browsing (strongest first), cited products, reason |
| `cut_dimension_rescue.md` | 2 | Whether a rejected dimension can be carried by one real product | could_carry, example product, values worth browsing |
| `vertical_dimension_link.md` | 3 | Which of the cut's dimensions and values one vertical carries | per dimension: applies, values, cited products, reason |
| `strict_mission_judge.md` | 5 | Keep or reject each candidate on correctness | keep, reason code, short reason |
| `shopper_value_judge.md` | 6 | Keep or reject each candidate on shopper value | keep, reason code, short reason |
| `mission_author.md` | 7 | Name and description | mission_name, description |

The LLM never sees product IDs. Where it must point at products it gets short
numbers (`[17, "title", {fields}]`) that code maps back to IDs; elsewhere it
gets titles and fields only. Every answer is checked by code; an answer that
fails the check is not used.

## Rules worth knowing

- A mission has one value per dimension; with two dimensions, both must hold.
- Pairs are ranked by `mission_priority`; ties go in alphabetical order of
  `dimension_id`.
- Only dimensions with `mission_eligible: true` make missions.
- LLM answers are cached in `<run-dir>/cache` once they pass the code check.
  A rerun sends only the calls without a valid cached answer. With
  `temperature: 0` a repeated call usually returns the same answer.
- Failed LLM calls are listed in the `*_failures.jsonl` files.
- Rerunning a command overwrites its output files, including manual edits.

Tests: `.venv/bin/python -m unittest tests.test_dimension_mission_workflow`
