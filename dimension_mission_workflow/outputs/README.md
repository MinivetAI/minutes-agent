# Outputs

Each command writes one folder here (or under `--run-dir`). The next command
reads from it. With `--super-category`, files hold only those supercategories.
These are first-cut drafts; see the module [README](../README.md).

Legend: **★ final result** · → read by the next command · no mark: for checking

```text
outputs/
├── catalog_prep/                          profile-catalog (no LLM; not in git, rebuild with profile-catalog)
│   ├── super_category_profiles.jsonl      → discover-dimensions
│   ├── mission_cut_registry.json          → generate-missions
│   ├── vertical_registry.json             → generate-missions
│   ├── catalog_profile_report.json          counts and coverage checks
│   └── catalog_profile_exclusions.jsonl     products left out, and why
│
├── dimensions/                            discover-dimensions
│   ├── dimensions.json                    ★ dimension list
│   ├── dimension_evidence.jsonl             why each dimension or value was suggested
│   └── dimension_discovery_failures.jsonl   failed LLM calls and invalid suggestions
│
├── missions/                              generate-missions
│   ├── cut_dimensions.jsonl                 dimensions and values that fit each cut
│   ├── cut_dimension_rejections.jsonl       dimensions that do not fit a cut
│   ├── cut_dimension_failures.jsonl         failed LLM calls (cut check, rescue)
│   ├── vertical_dimensions.jsonl            which of its cut's dimensions and values each vertical carries
│   ├── vertical_dimension_failures.jsonl    failed LLM calls (vertical check)
│   ├── mission_candidates.jsonl             every candidate the code listed, with its scope
│   ├── mission_rejections.jsonl             candidates the LLM judges rejected, with reason code
│   ├── mission_failures.jsonl               failed LLM calls (judges, naming), with stage
│   └── missions.jsonl                     ★ mission list
│
└── cache/                                 LLM answers that passed the code check (not in git)
```

## What each file holds

| File | One row is | Fields |
| --- | --- | --- |
| `super_category_profiles.jsonl` | a supercategory | `super_category`, `product_count`, `shelf_counts`, `sample_products` (up to 1,000, grouped by shelf; each `[product_id, title]` plus `{field: value}` when the product has catalog field values) |
| `mission_cut_registry.json` | a cut | `cut_id`, `level`, `path`, `product_count`, `included_children`, `sample_products` (up to 200) |
| `vertical_registry.json` | a vertical inside a cut | `vertical_id`, `cut_id`, `path`, `product_count`, `sample_products` (up to 200) |
| `catalog_profile_report.json` | the run | `sample_seed`, `products`, `products_by_excluded_path` (0 means the path matches nothing, likely a typo), `mission_cuts`, `products_without_a_cut_by_super_category`, `cut_paths_without_products`, `verticals`, `product_fields_not_in_catalog`, `skipped` (count per exclusion reason) |
| `catalog_profile_exclusions.jsonl` | a product left out | `product_id`, `product_title`, `taxonomy`, `reason`: `missing_id_or_title`, `duplicate_product_id`, `missing_taxonomy` (a level is empty or NA), `excluded_path` (under `catalog.excluded_paths`), `no_mission_cut` |
| `dimensions.json` ★ | a dimension | same format as `inputs/dimensions.json` |
| `dimension_evidence.jsonl` | a dimension suggested for one supercategory | `super_category`, `dimension_id`, `suggestion_type` (`new_dimension`, `known_dimension_gap`: existing dimension that also fits here, `new_values`: values added to a dimension already here), `new_values`, `why_explorable`, `evidence_product_ids` |
| `cut_dimensions.jsonl` | a dimension that fits a cut | `cut_id`, `dimension_id`, `applicable_values` (strongest first), `evidence_product_ids`, `reason`; `rescue_status` and `rescue_example` when it passed in the rescue step |
| `vertical_dimensions.jsonl` | a dimension checked for a vertical | `vertical_id`, `cut_id`, `dimension_id`, `qwen_applies`, `applicable_values`, `evidence_product_ids`, `reason` |
| `mission_candidates.jsonl` | a candidate | `candidate_id`, `cut_id`, `generation_rule`, `dimensions`, `applicable_verticals`, `scope_level`, `scope_path` |
| `mission_rejections.jsonl` | a rejected candidate | `candidate_id`, `stage` (`strict` or `shopper_value`), `reason_code`, `reason` |
| `missions.jsonl` ★ | a mission | `mission_id`, `mission_name`, `description`, `mission_type`, `super_category`, `cut_id` (where it was made), `scope_level` and `scope_path` (where its products sit), `applicable_verticals`, `dimensions`, `generation_rule` |

## Used downstream

- **`dimensions/dimensions.json`**: pass it to `generate-missions` with
  `--dimensions`, or copy it over `inputs/dimensions.json` to keep it.
- **`missions/missions.jsonl`**: input to mapping missions onto the full
  catalog, where product counts and scores are computed.

Rerunning a command overwrites its files, including manual edits.
