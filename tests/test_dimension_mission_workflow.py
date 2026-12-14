import csv
import io
import json
import socket
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from dimension_mission_workflow import cli
from dimension_mission_workflow.applicability import (
    evaluate_cut_dimensions,
    link_verticals,
    rescue_rejected_cut_dimensions,
)
from dimension_mission_workflow.catalog import CatalogError, build_catalog_artifacts, prompt_sample
from dimension_mission_workflow.dimensions import discover_dimensions, merge_dimensions
from dimension_mission_workflow.io import read_jsonl
from dimension_mission_workflow.llm import LlmError, QwenClient, run_batches
from dimension_mission_workflow.missions import (
    SHOPPER_REASON_CODES,
    STRICT_REASON_CODES,
    author_missions,
    generate_candidates,
    judge_candidates,
    scope_candidates,
)
from dimension_mission_workflow.reference import (
    load_dimensions,
    normalize_dimension,
    write_dimensions,
)


MISSION_ID = r"^[a-z0-9]+(?:_{1,2}[a-z0-9]+)*$"


class FakeClient:
    """Answers each stage with a function of the payload, then validates like QwenClient."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def chat_json(self, stage, system_prompt, user_payload, validate=None):
        self.calls.append((stage, user_payload))
        response = self.responses[stage](user_payload)
        return validate(response) if validate else response


def dimension(dimension_id, values=(), super_categories=("Grooming",), priority=0.5, **extra):
    row = {
        "dimension_id": dimension_id,
        "description": f"Definition of {dimension_id}.",
        "value_type": "list" if values else "boolean",
        "values": [{"value": value, "description": f"Meaning of {value}."} for value in values],
        "applicable_super_categories": list(super_categories),
        "mission_eligible": True,
        "mission_priority": priority,
    }
    row.update(extra)
    return normalize_dimension(row)


def cut(cut_id="Grooming/FaceCare", product_count=50, sample_ids=("p1", "p2")):
    parts = cut_id.split("/")
    fields = ("analytic_super_category", "analytic_category", "analytic_sub_category", "analytic_vertical")
    return {
        "cut_number": 1,
        "cut_id": cut_id,
        "level": fields[len(parts) - 1],
        "path": dict(zip(fields, parts)),
        "product_count": product_count,
        "included_children": {"FaceSerum": product_count},
        "sample_products": {"FaceCare > Serums > FaceSerum": [[pid, f"Product {pid}"] for pid in sample_ids]},
    }


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()


class CatalogTest(TempDirTest):
    FIELDS = [
        "product_id",
        "product_title",
        "analytic_super_category",
        "analytic_category",
        "analytic_sub_category",
        "analytic_vertical",
    ]

    def write_catalog(self, rows):
        path = self.root / "catalog.csv"
        fields = self.FIELDS + sorted({key for row in rows for key in row} - set(self.FIELDS))
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        return path

    def row(self, product_id, *taxonomy):
        return dict(zip(self.FIELDS, (product_id, f"Product {product_id}", *taxonomy)))

    def test_counts_and_samples_are_deterministic(self):
        path = self.write_catalog(
            [
                self.row("p1", "Food", "Snacks", "Chips", "PotatoChips"),
                self.row("p2", "Food", "Snacks", "Nuts", "MixedNuts"),
                self.row("p3", "Grooming", "FaceCare", "Serums", "FaceSerum"),
                self.row("p1", "Food", "Snacks", "Chips", "PotatoChips"),
            ]
        )
        cut_paths = ["Food/Snacks", "Grooming"]
        first = build_catalog_artifacts(path, {}, cut_paths)
        self.assertEqual(first, build_catalog_artifacts(path, {}, cut_paths))
        profiles, cuts, _, report, exclusions = first
        self.assertEqual(3, report["products"])
        self.assertEqual({"duplicate_product_id": 1}, report["skipped"])
        self.assertEqual("duplicate_product_id", exclusions[0]["reason"])
        self.assertEqual(["Food/Snacks", "Grooming"], [row["cut_id"] for row in cuts])
        self.assertEqual({"Chips": 1, "Nuts": 1}, cuts[0]["included_children"])
        self.assertEqual(
            {"Snacks > Chips > PotatoChips": [["p1", "Product p1"]], "Snacks > Nuts > MixedNuts": [["p2", "Product p2"]]},
            profiles[0]["sample_products"],
        )

    def test_cut_paths_deepest_wins_lists_allow_slashes_and_gaps_are_reported(self):
        path = self.write_catalog(
            [
                self.row("p1", "Toys", "Music", "Percussion", "Hand/ClashCymbals"),
                self.row("p2", "Toys", "Music", "Percussion", "Drums"),
                self.row("p3", "Food", "Staples", "Rice", "Basmati"),
                self.row("p4", "Food", "Snacks", "Chips", "Potato"),
                self.row("p5", "Food", "Snacks", "NA", "NA"),
                self.row("p6", "Paan", "Tobacco", "Cigarettes", "Cigarettes"),
            ]
        )
        cut_paths = [["Toys", "Music", "Percussion", "Hand/ClashCymbals"], "Toys/Music", "Food/Snacks", "Pets"]
        settings = {"excluded_paths": ["Food/Staples", "Paan", "Pets/Typo"]}
        profiles, cuts, _, report, exclusions = build_catalog_artifacts(path, settings, cut_paths)

        by_id = {row["cut_id"]: row for row in cuts}
        self.assertEqual(
            ["Food/Snacks", "Toys/Music", "Toys/Music/Percussion/Hand/ClashCymbals"], sorted(by_id)
        )
        deep = by_id["Toys/Music/Percussion/Hand/ClashCymbals"]
        self.assertEqual("analytic_vertical", deep["level"])
        self.assertEqual("Hand/ClashCymbals", deep["path"]["analytic_vertical"])
        self.assertEqual({"excluded_path": 2, "missing_taxonomy": 1}, report["skipped"])
        self.assertEqual({"Food/Staples": 1, "Paan": 1, "Pets/Typo": 0}, report["products_by_excluded_path"])
        reasons = {row["product_id"]: row["reason"] for row in exclusions}
        self.assertEqual({"p3": "excluded_path", "p5": "missing_taxonomy", "p6": "excluded_path"}, reasons)
        self.assertNotIn("Paan", {profile["super_category"] for profile in profiles})
        self.assertEqual(3, report["products_in_mission_cuts"])
        self.assertEqual(["Pets"], report["cut_paths_without_products"])

        _, cuts, _, report, exclusions = build_catalog_artifacts(path, {}, ["Toys/Music"])
        self.assertEqual({"Food": 2, "Paan": 1}, report["products_without_a_cut_by_super_category"])
        self.assertEqual({"missing_taxonomy": 1, "no_mission_cut": 3}, report["skipped"])
        with self.assertRaisesRegex(CatalogError, "listed twice"):
            build_catalog_artifacts(path, {}, ["Toys/Music", ["Toys", "Music"]])

    def test_verticals_inside_cuts_above_the_minimum_are_listed(self):
        rows = [self.row(f"s{i}", "Grooming", "Grooming", "FaceCare", "FaceSerum") for i in range(3)]
        rows += [self.row(f"w{i}", "Grooming", "Grooming", "FaceCare", "FaceWash") for i in range(2)]
        rows += [self.row("r1", "Grooming", "Grooming", "FaceCare", "Razor")]
        rows += [self.row(f"o{i}", "Grooming", "Grooming", "OralCare", "Toothpaste") for i in range(3)]
        rows += [self.row(f"x{i}", "Pets", "PetCare", "Food", "DogFood") for i in range(3)]  # no cut
        path = self.write_catalog(rows)
        _, cuts, verticals, report, _ = build_catalog_artifacts(
            path, {"min_vertical_products": 2},
            ["Grooming/Grooming/FaceCare", "Grooming/Grooming/OralCare/Toothpaste"],
        )
        by_id = {row["vertical_id"]: row for row in verticals}
        self.assertEqual(
            ["Grooming/Grooming/FaceCare/FaceSerum", "Grooming/Grooming/FaceCare/FaceWash",
             "Grooming/Grooming/OralCare/Toothpaste"],
            sorted(by_id),
        )  # Razor has 1 product; DogFood is in no cut
        self.assertEqual("Grooming/Grooming/FaceCare", by_id["Grooming/Grooming/FaceCare/FaceSerum"]["cut_id"])
        self.assertEqual(3, by_id["Grooming/Grooming/FaceCare/FaceSerum"]["product_count"])
        self.assertEqual("Grooming/Grooming/OralCare/Toothpaste", by_id["Grooming/Grooming/OralCare/Toothpaste"]["cut_id"])
        self.assertEqual(["Grooming > FaceCare > FaceSerum"], list(by_id["Grooming/Grooming/FaceCare/FaceSerum"]["sample_products"]))
        self.assertEqual(3, report["verticals"])
        self.assertEqual(8, report["products_in_verticals"])

    def test_samples_cover_every_shelf_before_repeating_one(self):
        def word(number):  # titles must differ in letters, not only in digits
            return "".join(chr(ord("a") + int(digit)) for digit in str(number))

        rows = [self.row(f"big{i}", "Food", "Snacks", "Chips", "Potato") for i in range(50)]
        rows += [self.row(f"small{i}", "Food", "Snacks", "Nuts", f"Nut{i}") for i in range(5)]
        for number, row in enumerate(rows):
            row["product_title"] = f"Snack {word(number)}"
        path = self.write_catalog(rows)
        profiles, cuts, _, _, _ = build_catalog_artifacts(
            path, {"sample_products_per_super_category": 10, "sample_products_per_cut": 6}, ["Food"]
        )
        sample = profiles[0]["sample_products"]
        self.assertEqual(10, sum(len(products) for products in sample.values()))
        self.assertEqual(6, len(sample))  # every one of the 6 shelves appears
        self.assertEqual(5, len(sample["Snacks > Chips > Potato"]))
        self.assertEqual(6, sum(len(products) for products in cuts[0]["sample_products"].values()))

    def test_samples_carry_listed_fields_only_when_they_add_a_value(self):
        rows = [
            {**self.row("p1", "Grooming", "FaceCare", "FaceWash", "FaceWash"),
             "product_title": "Vitamin C Face Wash", "type": "Facewash", "ideal_for": "Men & Women", "color": "Red"},
            {**self.row("p2", "Grooming", "FaceCare", "FaceWash", "FaceWash"),
             "product_title": "Neem Face Wash for Men", "type": "NA", "ideal_for": "Men", "color": "Blue"},
        ]
        path = self.write_catalog(rows)
        profiles, cuts, _, _, _ = build_catalog_artifacts(
            path, {"product_fields": ["type", "ideal_for"], "max_field_chars": 5}
        )
        sample = {row[0]: row for row in profiles[0]["sample_products"]["FaceCare > FaceWash > FaceWash"]}
        self.assertEqual(["p1", "Vitamin C Face Wash", {"type": "Facew", "ideal_for": "Men &"}], sample["p1"])
        self.assertEqual(["p2", "Neem Face Wash for Men"], sample["p2"])  # NA skipped, "Men" is in the title

        numbered, ids = prompt_sample(profiles[0]["sample_products"], numbered=True)
        titles, _ = prompt_sample(profiles[0]["sample_products"], numbered=False)
        shelf = "FaceCare > FaceWash > FaceWash"
        by_title = {row[1]: row for row in numbered[shelf]}
        self.assertEqual({"type": "Facew", "ideal_for": "Men &"}, by_title["Vitamin C Face Wash"][2])
        self.assertEqual(2, len(by_title["Neem Face Wash for Men"]))
        self.assertIn("Neem Face Wash for Men", titles[shelf])
        self.assertIn(["Vitamin C Face Wash", {"type": "Facew", "ideal_for": "Men &"}], titles[shelf])
        self.assertEqual({"p1", "p2"}, set(ids.values()))

        _, _, _, report, _ = build_catalog_artifacts(path, {"product_fields": ["type", "flavour"]})
        self.assertEqual(["flavour"], report["product_fields_not_in_catalog"])

    def test_field_values_count_as_said_only_as_whole_words(self):
        from dimension_mission_workflow.catalog import product_fields

        fields = product_fields({"minimum_age": "3", "ideal_for": "Men", "type": "Facewash"},
                                "Lego Set 35 Pieces with Compartment, Facewash", ["minimum_age", "ideal_for", "type"], 60)
        self.assertEqual({"minimum_age": "3", "ideal_for": "Men"}, fields)

    def test_seed_changes_the_pick_and_is_reported(self):
        rows = [self.row(f"p{i}", "Food", "Snacks", "Chips", "Potato") for i in range(40)]
        for number, row in enumerate(rows):
            row["product_title"] = "Chips " + "".join(chr(ord("a") + int(d)) for d in str(number))
        path = self.write_catalog(rows)

        def pick(seed):
            profiles, _, _, report, _ = build_catalog_artifacts(
                path, {"sample_seed": seed, "sample_products_per_super_category": 5}
            )
            self.assertEqual(seed, report["sample_seed"])
            return profiles[0]["sample_products"]

        self.assertEqual(pick(1), pick(1))
        self.assertNotEqual(pick(1), pick(2))

        config = json.loads((cli.INPUTS / "config.json").read_text(encoding="utf-8"))
        config["catalog"]["path"] = str(path)
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "mission_cuts.json").write_text(json.dumps({"cuts": ["Food"]}), encoding="utf-8")
        argv = ["x", "profile-catalog", "--seed", "random", "--run-dir", str(self.root / "out"),
                "--config", str(self.root / "config.json")]
        with mock.patch("sys.argv", argv), mock.patch("builtins.print"):
            cli.main()
        report = json.loads((self.root / "out" / "catalog_prep" / "catalog_profile_report.json").read_text())
        self.assertIsInstance(report["sample_seed"], int)

    def test_samples_keep_one_per_title_and_rotate_brands(self):
        rows = []
        for i in range(30):  # one camisole in 30 colours and sizes
            rows.append({**self.row(f"c{i}", "Women", "Innerwear", "Camisole", "Camisole"),
                         "product_title": f"Dollar Missy Women Camisole Pack of {i % 3 + 2} ({i} cm)",
                         "brand": "Dollar Missy"})
        for brand in ("Jockey", "Zivame", "Clovia"):
            for style in ("Lace", "Cotton", "Padded"):
                rows.append({**self.row(f"{brand}{style}", "Women", "Innerwear", "Camisole", "Camisole"),
                             "product_title": f"{brand} {style} Camisole", "brand": brand})
        path = self.write_catalog(rows)
        profiles, _, _, _, _ = build_catalog_artifacts(path, {"sample_products_per_super_category": 4})
        titles = [title for _, title in profiles[0]["sample_products"]["Innerwear > Camisole > Camisole"]]
        self.assertEqual(4, len(titles))
        self.assertEqual(1, sum("Dollar Missy" in title for title in titles))  # 30 variants count once
        self.assertEqual(4, len({title.split()[0] for title in titles}))  # every brand before a repeat

        profiles, _, _, _, _ = build_catalog_artifacts(path, {"sample_products_per_super_category": 100})
        self.assertEqual(10, sum(len(rows) for rows in profiles[0]["sample_products"].values()))


class VocabularyTest(TempDirTest):
    def test_dimensions_file_round_trips_unchanged(self):
        rows = {
            "dimensions": [
                {
                    "dimension_id": "active_ingredients",
                    "value_type": "list",
                    "description": "The key active.",
                    "does_not_apply_when": None,
                    "values": ["niacinamide", "vitamin_c"],
                    "value_explanations": {"vitamin_c": "Built around vitamin C."},
                    "applicable_super_categories": ["Grooming"],
                    "mission_eligible": True,
                    "mission_priority": 0.5,
                }
            ]
        }
        source = self.root / "dimensions.json"
        source.write_text(json.dumps(rows), encoding="utf-8")
        dimensions = load_dimensions(source)
        self.assertEqual("Built around vitamin C.", dimensions[0]["values"][1]["description"])
        write_dimensions(dimensions, self.root / "copy.json")
        self.assertEqual(rows, json.loads((self.root / "copy.json").read_text(encoding="utf-8")))

        rows["dimensions"][0]["value_explanations"] = {"retinol": "x"}
        source.write_text(json.dumps(rows), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "dimension 1: active_ingredients: value_explanations"):
            load_dimensions(source)

    def test_normalize_rejects_bad_hand_edits(self):
        base = {"dimension_id": "organic", "description": "Organic.", "value_type": "boolean"}
        for change, message in [
            ({"mission_priority": None}, "mission_priority"),
            ({"mission_priority": True}, "mission_priority"),
            ({"mission_priority": 1.5}, "mission_priority"),
            ({"mission_eligible": "yes"}, "mission_eligible"),
            ({"values": ["x"]}, "boolean"),
            ({"value_type": "list"}, "needs values"),
            ({"dimension_id": "Bad-Id"}, "invalid dimension_id"),
        ]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                normalize_dimension({**base, **change})


class DiscoveryTest(TempDirTest):
    PROFILE = {
        "super_category": "Grooming",
        "product_count": 2,
        "shelf_counts": {"FaceCare > Serums > FaceSerum": 2},
        "sample_products": {"FaceCare > Serums > FaceSerum": [["p1", "Vitamin C Serum"]]},
    }

    def test_from_scratch_requires_sample_evidence(self):
        proposal = {
            "dimension_id": "active_ingredients",
            "description": "The key active ingredient.",
            "value_type": "list",
            "values": [{"value": "vitamin_c", "description": "Built around vitamin C."}],
            "does_not_apply_when": "Only a trace amount.",
            "why_explorable": "Shoppers seek specific actives.",
            "evidence_products": [1],
        }
        client = FakeClient({"dimension_discovery": lambda payload: {"dimensions": [proposal]}})
        candidates, failures, _ = discover_dimensions([self.PROFILE], client, "prompt", 1)
        self.assertEqual([], failures)
        self.assertEqual("active_ingredients", candidates[0]["dimension_id"])
        self.assertEqual("Grooming", candidates[0]["super_category"])
        self.assertEqual("new_dimension", candidates[0]["suggestion_type"])
        self.assertEqual("Only a trace amount.", candidates[0]["dimension"]["does_not_apply_when"])
        self.assertEqual(
            [{"value": "vitamin_c", "description": "Built around vitamin C."}], candidates[0]["dimension"]["values"]
        )

        payload = client.calls[0][1]
        self.assertEqual({"FaceCare > Serums > FaceSerum": [[1, "Vitamin C Serum"]]}, payload["sample_products"])
        self.assertEqual(["p1"], candidates[0]["evidence_product_ids"])

        bad = {**proposal, "evidence_products": [1, 99]}
        client = FakeClient({"dimension_discovery": lambda payload: {"dimensions": [bad]}})
        candidates, failures, _ = discover_dimensions([self.PROFILE], client, "prompt", 1)
        self.assertEqual([], candidates)
        self.assertEqual("Grooming", failures[0]["super_category"])

    def test_gap_mode_reuses_known_definitions_and_drops_repeats(self):
        existing = [
            dimension("organic", super_categories=["Grooming"]),
            dimension("life_stages", ["adult", "teen"], super_categories=["Food"]),
        ]
        client = FakeClient(
            {
                "dimension_discovery": lambda payload: {
                    "dimensions": [
                        {"dimension_id": "organic", "why_explorable": "x", "evidence_products": ["1"]},
                        {"dimension_id": "life_stages", "why_explorable": "Teens shop apart.", "evidence_products": ["1"]},
                        {"dimension_id": "life_stages", "why_explorable": "Repeat.", "evidence_products": ["1"]},
                    ]
                }
            }
        )
        candidates, failures, _ = discover_dimensions([self.PROFILE], client, "prompt", 1, existing)
        self.assertEqual([], failures)
        self.assertEqual(["life_stages"], [row["dimension_id"] for row in candidates])
        self.assertEqual("known_dimension_gap", candidates[0]["suggestion_type"])
        self.assertEqual("Grooming", candidates[0]["super_category"])
        self.assertEqual(["adult", "teen"], [row["value"] for row in candidates[0]["dimension"]["values"]])
        self.assertEqual([], candidates[0]["new_values"])
        payload = client.calls[0][1]
        self.assertEqual(["organic"], [row["dimension_id"] for row in payload["existing_dimensions_for_super_category"]])
        self.assertEqual(["life_stages"], [row["dimension_id"] for row in payload["known_dimension_vocabulary"]])
        self.assertEqual(["adult", "teen"], payload["known_dimension_vocabulary"][0]["values"])

    def test_oversized_prompt_leaves_out_products_from_the_fullest_shelf(self):
        profile = {
            "super_category": "Grooming",
            "product_count": 6,
            "shelf_counts": {"A": 4, "B": 2},
            "sample_products": {
                "A": [[f"a{i}", f"Serum {'x' * 40} {i}"] for i in range(4)],
                "B": [[f"b{i}", f"Soap {'y' * 40} {i}"] for i in range(2)],
            },
        }
        client = FakeClient({"dimension_discovery": lambda payload: {"dimensions": []}})
        _, failures, trimmed = discover_dimensions([profile], client, "prompt", 1)
        full = len("prompt") + len(json.dumps(client.calls[0][1], ensure_ascii=False, sort_keys=True))
        self.assertEqual({}, trimmed)

        client = FakeClient({"dimension_discovery": lambda payload: {"dimensions": []}})
        _, failures, trimmed = discover_dimensions([profile], client, "prompt", 1, max_prompt_chars=full - 60)
        self.assertEqual([], failures)
        self.assertEqual({"Grooming": 2}, trimmed)
        sent = client.calls[0][1]["sample_products"]
        self.assertEqual([2, 2], [len(sent["A"]), len(sent["B"])])  # the fuller shelf A gave up two

    def test_gap_mode_adds_new_values_to_known_dimensions(self):
        existing = [
            dimension("actives", ["retinol"], super_categories=["Grooming"]),
            dimension("life_stages", ["adult"], super_categories=["Food"]),
            dimension("organic", super_categories=["Food"]),
        ]

        def answer(payload):
            return {
                "dimensions": [
                    {"dimension_id": "actives", "why_explorable": "Serums are bought by active.",
                     "new_values": [{"value": "retinol"}, {"value": "vitamin_c", "description": "Vitamin C led."}],
                     "evidence_products": [1]},
                    {"dimension_id": "life_stages", "why_explorable": "Teens shop apart.",
                     "new_values": ["teen"], "evidence_products": [1]},
                ]
            }

        client = FakeClient({"dimension_discovery": answer})
        candidates, failures, _ = discover_dimensions([self.PROFILE], client, "prompt", 1, existing)
        self.assertEqual([], failures)
        by_id = {row["dimension_id"]: row for row in candidates}
        self.assertEqual("new_values", by_id["actives"]["suggestion_type"])
        self.assertEqual(["vitamin_c"], by_id["actives"]["new_values"])  # retinol was already there
        self.assertEqual("known_dimension_gap", by_id["life_stages"]["suggestion_type"])
        self.assertEqual(["teen"], by_id["life_stages"]["new_values"])
        self.assertEqual(["retinol"], client.calls[0][1]["existing_dimensions_for_super_category"][0]["values"])

        merged = {row["dimension_id"]: row for row in merge_dimensions(candidates, existing)}
        self.assertEqual(["retinol", "vitamin_c"], [row["value"] for row in merged["actives"]["values"]])
        self.assertEqual("Vitamin C led.", merged["actives"]["values"][1]["description"])
        self.assertEqual(["adult", "teen"], [row["value"] for row in merged["life_stages"]["values"]])
        self.assertEqual(["Food", "Grooming"], merged["life_stages"]["applicable_super_categories"])
        self.assertEqual(["retinol"], [row["value"] for row in existing[0]["values"]])  # input untouched

        bad = FakeClient({"dimension_discovery": lambda payload: {"dimensions": [
            {"dimension_id": "organic", "why_explorable": "x", "new_values": ["certified"], "evidence_products": [1]}
        ]}})
        candidates, failures, _ = discover_dimensions([self.PROFILE], bad, "prompt", 1, existing)
        self.assertEqual([], candidates)
        self.assertIn("boolean dimension cannot get values", failures[0]["error"])

    def test_one_bad_proposal_does_not_lose_the_others(self):
        good = {"dimension_id": "organic", "description": "Organic.", "value_type": "boolean",
                "why_explorable": "x", "evidence_products": [1]}
        bad = {**good, "dimension_id": "vegan", "evidence_products": [99]}
        client = FakeClient({"dimension_discovery": lambda payload: {"dimensions": [bad, good]}})
        candidates, failures, _ = discover_dimensions([self.PROFILE], client, "prompt", 1)
        self.assertEqual(["organic"], [row["dimension_id"] for row in candidates])
        self.assertEqual("vegan", failures[0]["dimension_id"])
        self.assertIn("not in the sample", failures[0]["error"])

    def test_merge_skips_values_of_a_conflicting_value_type(self):
        boolean = {"super_category": "Food", "dimension": normalize_dimension(
            {"dimension_id": "organic", "description": "Organic.", "value_type": "boolean"})}
        listed = {"super_category": "Pets", "dimension": normalize_dimension(
            {"dimension_id": "organic", "description": "Organic.", "value_type": "list", "values": ["certified"]})}
        (merged,) = merge_dimensions([boolean, listed])
        self.assertEqual(([], ["Food", "Pets"]), (merged["values"], merged["applicable_super_categories"]))
        output = self.root / "dimensions.json"
        write_dimensions([merged], output)
        self.assertEqual("boolean", load_dimensions(output)[0]["value_type"])

    def test_merge_makes_one_row_per_dimension(self):
        def suggestion(super_category, *args, **kwargs):
            row = dimension(*args, **kwargs)
            return {"super_category": super_category, "dimension_id": row["dimension_id"], "dimension": row}

        existing = [dimension("life_stages", ["adult"], super_categories=["Food"])]
        suggestions = [
            suggestion("Grooming", "life_stages", ["adult", "teen"]),
            suggestion("Food", "organic", description="First definition."),
            suggestion("Pets", "organic", description="Second definition."),
        ]
        merged = {row["dimension_id"]: row for row in merge_dimensions(suggestions, existing)}
        self.assertEqual(["life_stages", "organic"], sorted(merged))
        self.assertEqual(["Food", "Grooming"], merged["life_stages"]["applicable_super_categories"])
        self.assertEqual(["adult", "teen"], [row["value"] for row in merged["life_stages"]["values"]])
        self.assertEqual(["Food", "Pets"], merged["organic"]["applicable_super_categories"])
        self.assertEqual("First definition.", merged["organic"]["description"])
        self.assertEqual(["Food"], existing[0]["applicable_super_categories"])  # input untouched

        output = self.root / "dimensions.json"
        write_dimensions(merged.values(), output)
        self.assertEqual(2, len(load_dimensions(output)))  # same format as inputs/dimensions.json


class ApplicabilityTest(TempDirTest):
    def test_evaluate_keeps_value_order_and_skips_ineligible_and_small_cuts(self):
        dimensions = [
            dimension("active_ingredients", ["niacinamide", "vitamin_c", "retinol"]),
            dimension("organic"),
            dimension("pet_species", ["dog"], mission_eligible=False),
            dimension("cuisine", ["thai"], super_categories=["Food"]),
        ]

        def answer(payload):
            ids = [row["dimension_id"] for row in payload["dimensions"]]
            self.assertEqual(["active_ingredients", "organic"], ids)
            self.assertEqual("Meaning of vitamin_c.", payload["dimensions"][0]["values"][1]["description"])
            return {
                "verdicts": [
                    {
                        "dimension_id": "active_ingredients",
                        "applies": True,
                        "applicable_values": ["vitamin_c", "made_up", "niacinamide"],
                        "evidence_products": [1, 999, "x"],
                        "reason": "Serums.",
                    },
                    {"dimension_id": "organic", "applies": False, "reason": "No."},
                ]
            }

        client = FakeClient({"cut_dimension_applicability": answer})
        cuts = [cut(), cut("Grooming/Tiny", product_count=3)]
        rows, failures = evaluate_cut_dimensions(cuts, dimensions, client, "prompt", 10, 1, min_cut_products=20)
        self.assertEqual([], failures)
        self.assertEqual(1, len(client.calls))
        by_id = {row["dimension_id"]: row for row in rows}
        self.assertEqual(["vitamin_c", "niacinamide"], by_id["active_ingredients"]["applicable_values"])
        self.assertEqual(["p1"], by_id["active_ingredients"]["evidence_product_ids"])
        self.assertFalse(by_id["organic"]["qwen_applies"])

    def test_missing_verdict_fails_only_that_dimension(self):
        dimensions = [dimension("organic"), dimension("vegan")]

        def answer(payload):
            ids = [row["dimension_id"] for row in payload["dimensions"]]
            return {"verdicts": [{"dimension_id": "organic", "applies": True}] if "organic" in ids else []}

        rows, failures = evaluate_cut_dimensions(
            [cut()], dimensions, FakeClient({"cut_dimension_applicability": answer}), "prompt", 10, 1
        )
        self.assertEqual(["organic"], [row["dimension_id"] for row in rows])
        self.assertEqual([{"cut_id": "Grooming/FaceCare", "dimension_id": "vegan"}], [
            {key: failure[key] for key in ("cut_id", "dimension_id")} for failure in failures
        ])

    def test_rescue_updates_negative_verdicts(self):
        dimensions = [dimension("active_ingredients", ["vitamin_c"]), dimension("organic"), dimension("vegan")]
        records = [
            {"cut_id": "Grooming/FaceCare", "dimension_id": name, "qwen_applies": False, "applicable_values": [],
             "evidence_product_ids": [], "reason": "first pass"}
            for name in ("active_ingredients", "organic", "vegan")
        ]

        def answer(payload):
            name = payload["dimension"]["dimension_id"]
            if name == "active_ingredients":
                return {"could_carry": True, "applicable_values": ["vitamin_c"], "evidence_products": [2], "example": "A serum", "reason": "Yes."}
            if name == "organic":
                return {"could_carry": False, "reason": "No."}
            return {"could_carry": "maybe"}

        rows, failures = rescue_rejected_cut_dimensions(
            records, [cut()], dimensions, FakeClient({"cut_dimension_rescue": answer}), "prompt", 1
        )
        by_id = {row["dimension_id"]: row for row in rows}
        self.assertEqual("rescued", by_id["active_ingredients"]["rescue_status"])
        self.assertTrue(by_id["active_ingredients"]["qwen_applies"])
        self.assertEqual(["vitamin_c"], by_id["active_ingredients"]["applicable_values"])
        self.assertEqual(["p2"], by_id["active_ingredients"]["evidence_product_ids"])
        self.assertEqual("confirmed_not_applicable", by_id["organic"]["rescue_status"])
        self.assertEqual("failed", by_id["vegan"]["rescue_status"])
        self.assertEqual(["vegan"], [row["dimension_id"] for row in failures])


def cut_dimension(dimension_id, values=(), priority=0.5, cut_id="Grooming/FaceCare"):
    """A row of cut_dimensions.jsonl and the dimension it refers to."""
    row = {"cut_id": cut_id, "dimension_id": dimension_id, "applicable_values": list(values)}
    return row, dimension(dimension_id, values, priority=priority)


def generate(cuts, specs, settings):
    rows = [row for row, _ in specs]
    dimensions = list({row["dimension_id"]: row for _, row in specs}.values())
    return generate_candidates(cuts, rows, dimensions, settings)


class MissionTest(TempDirTest):
    def test_candidate_ids_are_valid_for_long_and_odd_labels(self):
        long_values = ["a" * 60, "b" * 60]
        cuts = [cut("Grooming/Face Care & More!!")]
        rows = [
            cut_dimension("first_dimension", long_values, cut_id=cuts[0]["cut_id"]),
            cut_dimension("second_dimension", ["c" * 60], cut_id=cuts[0]["cut_id"]),
        ]
        candidates, _ = generate(cuts, rows, {})
        self.assertTrue(candidates)
        for candidate in candidates:
            self.assertRegex(candidate["candidate_id"], MISSION_ID)

    def test_pairs_follow_priority_and_caps(self):
        rows = [
            cut_dimension("active_ingredients", ["vitamin_c", "niacinamide", "retinol"], priority=0.9),
            cut_dimension("skin_type", ["oily", "dry"], priority=0.7),
            cut_dimension("organic", priority=0.2),
        ]
        settings = {
            "max_values_per_dimension": 2,
            "max_candidates_per_dimension_pair": 2,
            "max_pair_candidates_per_cut": 3,
        }
        candidates, report = generate([cut()], rows, settings)
        singles = [row for row in candidates if row["generation_rule"] == "single_dimension"]
        pairs = [row for row in candidates if row["generation_rule"] == "dimension_pair"]
        self.assertEqual(5, len(singles))  # 2 actives (capped) + 2 skin types + organic
        self.assertEqual({"pairs": 3, "pairs_before_cap": 6, "singles": 5}, report["per_cut"]["Grooming/FaceCare"])

        def signature(candidate):
            return [(axis["dimension_id"], [row["value"] for row in axis["values"]]) for axis in candidate["dimensions"]]

        self.assertEqual(
            [
                [("active_ingredients", ["vitamin_c"]), ("skin_type", ["oily"])],
                [("active_ingredients", ["vitamin_c"]), ("skin_type", ["dry"])],
                [("active_ingredients", ["vitamin_c"]), ("organic", [])],
            ],
            [signature(row) for row in pairs],
        )
        with self.assertRaisesRegex(ValueError, "not in mission_cut_registry"):
            generate([cut()], [cut_dimension("organic", cut_id="Other")], {})

    def test_definitions_come_from_the_dimensions_file(self):
        row, active = cut_dimension("active_ingredients", ["niacinamide", "vitamin_c"])
        active["does_not_apply_when"] = "Trace only."
        row["applicable_values"] = ["vitamin_c", "typo", "niacinamide"]  # hand edit
        candidates, _ = generate_candidates([cut()], [row], [active], {})
        first = candidates[0]["dimensions"][0]
        self.assertEqual(["vitamin_c", "niacinamide"], [c["dimensions"][0]["values"][0]["value"] for c in candidates])
        self.assertEqual("Meaning of vitamin_c.", first["values"][0]["description"])
        self.assertEqual("Trace only.", first["does_not_apply_when"])
        with self.assertRaisesRegex(ValueError, "not in the dimensions file"):
            generate_candidates([cut()], [row], [], {})

    def test_judges_then_author_produce_review_rows(self):
        cuts = [cut()]
        rows = [cut_dimension("active_ingredients", ["vitamin_c", "mandelic_acid"]), cut_dimension("organic")]
        candidates, _ = generate(cuts, rows, {})
        self.assertEqual(5, len(candidates))

        def label(candidate):
            return "+".join(
                "+".join(row["value"] for row in axis["values"]) or axis["dimension_id"]
                for axis in candidate["dimensions"]
            )

        def strict(payload):
            verdicts = []
            for row in payload["candidates"]:
                keep = "mandelic_acid" not in label(row)
                verdicts.append({"candidate_id": row["candidate_id"], "keep": keep,
                                 "reason_code": "" if keep else "category_mismatch", "reason": "r"})
            return {"verdicts": verdicts}

        def shopper(payload):
            return {
                "verdicts": [
                    {"candidate_id": row["candidate_id"], "keep": label(row) != "organic",
                     "reason_code": "" if label(row) != "organic" else "weak_shopper_value"}
                    for row in payload["candidates"]
                ]
            }

        def author(payload):
            return {
                "missions": [
                    {"candidate_id": row["candidate_id"], "mission_name": f"{label(row)} Face Care",
                     "description": "This mission includes face serums. Each is built around the active."}
                    for row in payload["candidates"]
                ]
            }

        client = FakeClient({"mission_strict_judge": strict, "mission_shopper_value_judge": shopper, "mission_authoring": author})
        kept, rejected, failures = judge_candidates(candidates, cuts, client, "p", "strict", STRICT_REASON_CODES)
        self.assertEqual(
            {"FaceCare > Serums > FaceSerum": ["Product p1", "Product p2"]},
            client.calls[0][1]["cut"]["sample_products"],
        )
        self.assertEqual(3, len(kept))
        self.assertEqual({"category_mismatch"}, {row["reason_code"] for row in rejected})
        kept, rejected, _ = judge_candidates(kept, cuts, client, "p", "shopper_value", SHOPPER_REASON_CODES)
        self.assertEqual({"vitamin_c", "vitamin_c+organic"}, {label(row) for row in kept})
        missions, failures = author_missions(kept, cuts, client, "p")
        self.assertEqual([], failures)
        self.assertEqual(2, len(missions))
        (mission,) = [row for row in missions if row["generation_rule"] == "single_dimension"]
        self.assertEqual("vitamin_c Face Care", mission["mission_name"])
        self.assertEqual("Grooming", mission["super_category"])
        self.assertEqual("analytic_category", mission["scope_level"])
        self.assertEqual("Grooming/FaceCare", mission["scope_path"])
        self.assertEqual([{"dimension_id": "active_ingredients", "values": ["vitamin_c"]}], mission["dimensions"])
        self.assertNotIn("review_status", mission)
        authoring_stages = [stage for stage, _ in client.calls if stage == "mission_authoring"]
        self.assertEqual(1, len(authoring_stages))

    def test_judge_fails_closed_and_copy_problems_are_failures(self):
        candidates, _ = generate([cut()], [cut_dimension("organic"), cut_dimension("vegan")], {})
        client = FakeClient(
            {
                "mission_strict_judge": lambda payload: {
                    "verdicts": [{"candidate_id": payload["candidates"][0]["candidate_id"], "keep": True}]
                    if [axis["dimension_id"] for row in payload["candidates"] for axis in row["dimensions"]] == ["organic"]
                    else []
                },
                "mission_authoring": lambda payload: {
                    "missions": [{"candidate_id": row["candidate_id"], "mission_name": "", "description": "x"}
                                 for row in payload["candidates"]]
                },
            }
        )
        kept, rejected, failures = judge_candidates(candidates, [cut()], client, "p", "strict", STRICT_REASON_CODES)
        self.assertEqual(1, len(kept))
        self.assertEqual([], rejected)  # failures are listed once, in failures
        self.assertEqual(["strict", "strict"], [row["stage"] for row in failures])
        missions, failures = author_missions(kept, [cut()], client, "p")
        self.assertEqual([], missions)
        self.assertIn("name and description", failures[0]["error"])
        self.assertEqual("author", failures[0]["stage"])

        too_long = FakeClient({"mission_authoring": lambda payload: {"missions": [
            {"candidate_id": row["candidate_id"], "mission_name": "One Two Three Four Five Six Seven", "description": "x"}
            for row in payload["candidates"]]}})
        missions, failures = author_missions(kept, [cut()], too_long, "p")
        self.assertIn("2 to 6 words", failures[0]["error"])


class BatchRunnerTest(unittest.TestCase):
    def test_failed_batches_are_split_until_the_bad_item_is_alone(self):
        calls = []

        def run_one(batch):
            calls.append(list(batch))
            if "bad" in batch:
                raise ValueError("bad item")
            return [item.upper() for item in batch]

        results, failures = run_batches([["a", "b", "bad", "c"]], run_one, lambda item: {"item": item}, 2)
        self.assertEqual(["A", "B", "C"], sorted(results))
        self.assertEqual([{"item": "bad", "error": "ValueError: bad item"}], failures)
        self.assertIn(["bad"], calls)

    def test_request_failures_are_not_split(self):
        calls = []

        def run_one(batch):
            calls.append(list(batch))
            raise LlmError("endpoint down")

        results, failures = run_batches([["a", "b", "c", "d"]], run_one, lambda item: {"item": item}, 2)
        self.assertEqual([], results)
        self.assertEqual(1, len(calls))
        self.assertEqual(["a", "b", "c", "d"], [row["item"] for row in failures])


def http_response(content):
    body = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
    response = mock.MagicMock()
    response.read.return_value = body
    response.__enter__.return_value = response
    return response


class QwenClientTest(TempDirTest):
    def client(self, **settings):
        return QwenClient({"endpoint": "http://host/v1", "model": "qwen", "max_attempts": 2, **settings}, self.root)

    def require_ok(self, response):
        if response.get("ok") is not True:
            raise ValueError("not ok")
        return "parsed"

    def test_only_validated_responses_are_cached(self):
        client = self.client()
        with mock.patch("urllib.request.urlopen", return_value=http_response('{"ok": false}')) as urlopen:
            with self.assertRaises(ValueError):
                client.chat_json("stage", "sys", {"x": 1}, self.require_ok)
            self.assertEqual([], list(self.root.rglob("*.json")))
        with mock.patch("urllib.request.urlopen", return_value=http_response('```json\n{"ok": true}\n```')) as urlopen:
            self.assertEqual("parsed", client.chat_json("stage", "sys", {"x": 1}, self.require_ok))
            self.assertEqual("parsed", client.chat_json("stage", "sys", {"x": 1}, self.require_ok))
            self.assertEqual(1, urlopen.call_count)

    def test_invalid_or_corrupt_cache_is_refetched(self):
        client = self.client()
        with mock.patch("urllib.request.urlopen", return_value=http_response('{"ok": true}')):
            client.chat_json("stage", "sys", {"x": 1}, self.require_ok)
        (cache_file,) = list(self.root.rglob("*.json"))
        for stale in ('{"ok": false}', "{not json"):
            cache_file.write_text(stale, encoding="utf-8")
            with mock.patch("urllib.request.urlopen", return_value=http_response('{"ok": true}')) as urlopen:
                self.assertEqual("parsed", client.chat_json("stage", "sys", {"x": 1}, self.require_ok))
                self.assertEqual(1, urlopen.call_count)

    @mock.patch("time.sleep")
    def test_client_errors_are_not_retried_but_timeouts_are(self, _sleep):
        client = self.client()
        bad_request = urllib.error.HTTPError("http://host", 400, "Bad", {}, io.BytesIO(b"context too long"))
        with mock.patch("urllib.request.urlopen", side_effect=bad_request) as urlopen:
            with self.assertRaisesRegex(LlmError, "HTTP 400: context too long"):
                client.chat_json("stage", "sys", {"x": 2})
            self.assertEqual(1, urlopen.call_count)
        with mock.patch(
            "urllib.request.urlopen", side_effect=[socket.timeout("slow"), http_response('{"ok": true}')]
        ) as urlopen:
            self.assertEqual("parsed", client.chat_json("stage", "sys", {"x": 3}, self.require_ok))
            self.assertEqual(2, urlopen.call_count)

    def test_oversized_prompt_is_refused(self):
        with self.assertRaisesRegex(LlmError, "max_input_chars"):
            self.client(max_input_chars=10).chat_json("stage", "system prompt", {"x": "long"})


class VerticalTest(TempDirTest):
    FIELDS = ("analytic_super_category", "analytic_category", "analytic_sub_category", "analytic_vertical")

    def vertical(self, path, cut_id="G/G/FaceCare"):
        parts = path.split("/")
        return {
            "vertical_id": path, "cut_id": cut_id, "path": dict(zip(self.FIELDS, parts)), "product_count": 30,
            "sample_products": {" > ".join(parts[1:]): [[f"{parts[-1]}1", f"{parts[-1]} one"]]},
        }

    def test_link_asks_only_what_fits_the_cut_and_copies_a_vertical_that_is_its_cut(self):
        dimensions = [
            normalize_dimension(dimension("actives", ["vitamin_c", "retinol", "charcoal"])),
            normalize_dimension(dimension("organic")),
            normalize_dimension(dimension("pet_species", ["dog"])),
        ]
        cut_rows = [
            {"cut_id": "G/G/FaceCare", "dimension_id": "actives", "value_type": "list", "qwen_applies": True,
             "applicable_values": ["vitamin_c", "retinol"], "evidence_product_ids": []},
            {"cut_id": "G/G/FaceCare", "dimension_id": "pet_species", "value_type": "list", "qwen_applies": False,
             "applicable_values": [], "evidence_product_ids": []},
            {"cut_id": "G/G/OralCare/Toothpaste", "dimension_id": "organic", "value_type": "boolean",
             "qwen_applies": True, "applicable_values": [], "evidence_product_ids": ["t1"]},
        ]
        asked = []

        def answer(payload):
            asked.append(payload)
            return {"verdicts": [{"dimension_id": "actives", "applies": True,
                                  "applicable_values": ["vitamin_c", "charcoal"], "evidence_products": [1]}]}

        verticals = [self.vertical("G/G/FaceCare/FaceSerum"),
                     self.vertical("G/G/OralCare/Toothpaste", cut_id="G/G/OralCare/Toothpaste")]
        rows, failures = link_verticals(verticals, cut_rows, dimensions, FakeClient({"vertical_dimension_link": answer}), "p")
        self.assertEqual([], failures)
        self.assertEqual(1, len(asked))  # the toothpaste vertical is its own cut: copied, not asked
        self.assertEqual(["actives"], [row["dimension_id"] for row in asked[0]["dimensions"]])  # not pet_species
        self.assertEqual(["vitamin_c", "retinol"], [v["value"] for v in asked[0]["dimensions"][0]["values"]])
        by_vertical = {row["vertical_id"]: row for row in rows}
        self.assertEqual(["vitamin_c"], by_vertical["G/G/FaceCare/FaceSerum"]["applicable_values"])  # charcoal dropped
        self.assertEqual(["FaceSerum1"], by_vertical["G/G/FaceCare/FaceSerum"]["evidence_product_ids"])
        self.assertTrue(by_vertical["G/G/OralCare/Toothpaste"]["qwen_applies"])
        self.assertEqual("G/G/FaceCare", by_vertical["G/G/FaceCare/FaceSerum"]["cut_id"])

    def test_scope_is_the_deepest_level_shared_by_the_verticals_that_carry_every_value(self):
        verticals = [self.vertical(p) for p in (
            "G/G/FaceCare/FaceSerum", "G/G/FaceCare/FaceWash", "G/G/FaceCare/FaceRazor")]
        verticals.append(self.vertical("G/G/HairCare/Shampoo", cut_id="G/G"))
        verticals.append(self.vertical("G/G/BodyCare/Lotion", cut_id="G/G"))

        def link(vertical_id, dimension_id, values=(), applies=True):
            return {"vertical_id": vertical_id, "dimension_id": dimension_id,
                    "qwen_applies": applies, "applicable_values": list(values)}

        links = [
            link("G/G/FaceCare/FaceSerum", "actives", ["vitamin_c", "retinol"]),
            link("G/G/FaceCare/FaceWash", "actives", ["vitamin_c"]),
            link("G/G/FaceCare/FaceRazor", "actives", applies=False),
            link("G/G/FaceCare/FaceSerum", "fragrance_free"),
            link("G/G/HairCare/Shampoo", "actives", ["vitamin_c"]),
            link("G/G/BodyCare/Lotion", "actives", ["vitamin_c"]),
        ]

        cuts = [{"cut_id": "G/G/FaceCare", "level": "analytic_sub_category"},
                {"cut_id": "G/G", "level": "analytic_category"}]

        def mission(cut_id, *axes):
            return {"candidate_id": "m", "cut_id": cut_id,
                    "dimensions": [{"dimension_id": d, "values": [{"value": x} for x in v]} for d, v in axes]}

        def scope_missions(candidates, verticals, links, failed=()):
            return scope_candidates(candidates, cuts, verticals, links, failed)

        vitamin_c = scope_missions([mission("G/G/FaceCare", ("actives", ["vitamin_c"]))], verticals, links)[0]
        self.assertEqual(("analytic_sub_category", "G/G/FaceCare"), (vitamin_c["scope_level"], vitamin_c["scope_path"]))
        self.assertEqual(["G/G/FaceCare/FaceSerum", "G/G/FaceCare/FaceWash"], vitamin_c["applicable_verticals"])

        pair = scope_missions([mission("G/G/FaceCare", ("actives", ["retinol"]), ("fragrance_free", []))], verticals, links)[0]
        self.assertEqual(("analytic_vertical", "G/G/FaceCare/FaceSerum"), (pair["scope_level"], pair["scope_path"]))

        across = scope_missions([mission("G/G", ("actives", ["vitamin_c"]))], verticals, links)[0]
        self.assertEqual(("analytic_category", "G/G"), (across["scope_level"], across["scope_path"]))

        failed = [{"vertical_id": "G/G/FaceCare/FaceRazor", "dimension_id": "fragrance_free"}]
        unsure = scope_missions([mission("G/G/FaceCare", ("fragrance_free", []))], verticals, links, failed)[0]
        self.assertEqual("analytic_sub_category", unsure["scope_level"])  # a failed check counts as carrying it

        nothing = scope_missions([mission("G/G/FaceCare", ("actives", ["charcoal"]))], verticals, links)[0]
        self.assertEqual(("analytic_sub_category", "G/G/FaceCare", []),
                         (nothing["scope_level"], nothing["scope_path"], nothing["applicable_verticals"]))


class CliTest(TempDirTest):
    def test_commands_chain_through_the_output_folders_for_one_super_category(self):
        catalog = self.root / "catalog.csv"
        catalog.write_text(
            "product_id,product_title,analytic_super_category,analytic_category,"
            "analytic_sub_category,analytic_vertical\n"
            + "".join(f"p{i},Vitamin C Serum {i},Grooming,FaceCare,Serums,FaceSerum\n" for i in range(25))
            + "".join(f"r{i},Twin Blade Razor {i},Grooming,FaceCare,Shaving,FaceRazor\n" for i in range(25))
            + "".join(f"d{i},Dog Shampoo {i},Pets,PetCare,Grooming,DogShampoo\n" for i in range(25)),
            encoding="utf-8",
        )
        config = json.loads((cli.INPUTS / "config.json").read_text(encoding="utf-8"))
        config["catalog"]["path"] = str(catalog)
        (self.root / "config.json").write_text(json.dumps(config), encoding="utf-8")
        (self.root / "mission_cuts.json").write_text(
            json.dumps({"cuts": ["Grooming/FaceCare", "Pets/PetCare"]}), encoding="utf-8"
        )

        def answer(stage, payload):
            if stage == "dimension_discovery":
                return {"dimensions": [{
                    "dimension_id": "active_ingredients", "description": "Key active.", "value_type": "list",
                    "values": [{"value": "vitamin_c", "description": "Built around vitamin C."}],
                    "why_explorable": "Shoppers seek actives.", "evidence_products": [1]}]}
            if stage == "cut_dimension_applicability":
                return {"verdicts": [{"dimension_id": row["dimension_id"], "applies": True,
                                      "applicable_values": ["vitamin_c"], "evidence_products": [2]}
                                     for row in payload["dimensions"]]}
            if stage == "vertical_dimension_link":
                serum = payload["vertical"]["vertical_id"].endswith("FaceSerum")
                return {"verdicts": [{"dimension_id": row["dimension_id"], "applies": serum,
                                      "applicable_values": ["vitamin_c"] if serum else [],
                                      "evidence_products": [1] if serum else []}
                                     for row in payload["dimensions"]]}
            if stage == "mission_authoring":
                return {"missions": [{"candidate_id": row["candidate_id"], "mission_name": "Vitamin C Face Care",
                                      "description": "Face serums built around vitamin C."}
                                     for row in payload["candidates"]]}
            return {"verdicts": [{"candidate_id": row["candidate_id"], "keep": True} for row in payload["candidates"]]}

        calls = []

        class Client:
            def __init__(self, *args):
                pass

            def chat_json(self, stage, prompt, payload, validate):
                calls.append((stage, payload))
                return validate(answer(stage, payload))

        run = self.root / "outputs"
        dimensions = run / "dimensions" / "dimensions.json"
        steps = [
            ["profile-catalog"],
            ["discover-dimensions", "--super-category", "Grooming"],
            ["generate-missions", "--dimensions", str(dimensions), "--super-category", "Grooming"],
        ]

        def run_step(step):
            argv = ["x", *step, "--run-dir", str(run), "--config", str(self.root / "config.json")]
            with mock.patch.object(cli, "QwenClient", Client), mock.patch("builtins.print"), \
                    mock.patch("sys.argv", argv):
                cli.main()

        for step in steps:
            run_step(step)
        discovered = [payload["super_category"] for stage, payload in calls if stage == "dimension_discovery"]
        self.assertEqual(["Grooming"], discovered)
        self.assertEqual(
            {"Grooming/FaceCare"},
            {payload["cut"]["cut_id"] for stage, payload in calls if "cut" in payload},
        )
        self.assertEqual(["active_ingredients"], [row["dimension_id"] for row in load_dimensions(dimensions)])
        self.assertEqual(["vitamin_c"], read_jsonl(run / "missions" / "cut_dimensions.jsonl")[0]["applicable_values"])
        linked = read_jsonl(run / "missions" / "vertical_dimensions.jsonl")
        self.assertEqual(
            {"Grooming/FaceCare/Serums/FaceSerum": True, "Grooming/FaceCare/Shaving/FaceRazor": False},
            {row["vertical_id"]: row["qwen_applies"] for row in linked},
        )
        (mission,) = read_jsonl(run / "missions" / "missions.jsonl")
        self.assertEqual("Vitamin C Face Care", mission["mission_name"])
        self.assertEqual("Grooming/FaceCare", mission["cut_id"])
        self.assertEqual("analytic_vertical", mission["scope_level"])  # only face serums carry vitamin C
        self.assertEqual("Grooming/FaceCare/Serums/FaceSerum", mission["scope_path"])
        self.assertEqual(["Grooming/FaceCare/Serums/FaceSerum"], mission["applicable_verticals"])
        for name, folder in cli.FOLDER_OF.items():
            self.assertTrue((run / folder / name).exists(), name)
        with self.assertRaisesRegex(SystemExit, "unknown supercategories.*available: Grooming, Pets"):
            run_step(["generate-missions", "--super-category", "Grooming", "--super-category", "Toys"])

    def test_shipped_inputs_load(self):
        dimensions = load_dimensions(cli.INPUTS / "dimensions.json")
        self.assertEqual(41, len(dimensions))
        by_id = {row["dimension_id"]: row for row in dimensions}
        self.assertFalse(by_id["new_to_indian_retail"]["mission_eligible"])
        config = json.loads((cli.INPUTS / "config.json").read_text(encoding="utf-8"))
        self.assertEqual("catalog.csv", config["catalog"]["path"])
        inputs = {path.name for path in cli.INPUTS.iterdir()}
        self.assertLessEqual({"config.json", "dimensions.json", "mission_cuts.json"}, inputs)
        self.assertLessEqual(
            inputs, {"catalog.csv", "config.json", "dimensions.json", "mission_cuts.json", "missions.jsonl"}
        )
        cuts = json.loads((cli.INPUTS / config["catalog"]["mission_cuts_file"]).read_text(encoding="utf-8"))["cuts"]
        self.assertEqual(115, len(cuts))
        self.assertIn("Grooming/Grooming/FaceCare", cuts)
        for name, shown_as in (
            ("dimension_discovery.md", "`[number, title]`"),
            ("cut_dimension_applicability.md", "`[number, title]`"),
            ("cut_dimension_rescue.md", "`[number, title]`"),
            ("vertical_dimension_link.md", "`[number, title]`"),
            ("strict_mission_judge.md", "each product is its title"),
            ("shopper_value_judge.md", "each product is its title"),
            ("mission_author.md", "each product is its title"),
        ):
            text = cli._prompt(name)
            self.assertIn(shown_as, text)
            self.assertNotIn("product_id", text)
            self.assertNotIn("dimension_key", text)


if __name__ == "__main__":
    unittest.main()
