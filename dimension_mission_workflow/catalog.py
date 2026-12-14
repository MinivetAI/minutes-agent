"""Read the catalog once: count every product, group products, pick examples.

Products are left out first, each with its reason in the exclusions file:
no ID or title, a repeated ID, a missing taxonomy level (empty, "NA", ...), or
a path listed in `catalog.excluded_paths` (config), e.g. "PaanCorner" skips that
whole supercategory.

Three groupings are built from the rest:

- one profile per supercategory (input to `discover-dimensions`);
- mission cuts (input to `generate-missions`): the hand-picked paths in
  `inputs/mission_cuts.json`. Each product goes to the deepest path that
  matches it, so cuts never overlap; a product no path matches is skipped
  and reported;
- verticals (input to `generate-missions`): every vertical inside a cut with at least
  `catalog.min_vertical_products` products. Missions are not made per
  vertical; verticals only show which dimension values each one carries, so a
  mission can be tagged at the level its products actually sit.

Example products are picked for variety. On each shelf (category >
sub-category > vertical) a title is kept once, ignoring numbers and
punctuation, so colour and size variants of one product count once; then
brands take turns, so no brand repeats before every brand on the shelf has one.
Shelves then take turns too (round robin) until the limit is reached. Ties
follow a content hash, so CSV row order never changes the pick. Examples are
stored with real product IDs, grouped by shelf. A product also carries the
catalog fields listed in `catalog.product_fields` (config) when it has a value
for them that its title does not already say:

    {"FaceCare > Face Wash": [["product_id", "title", {"type": "Facewash"}],
                               ["product_id", "title"], ...], ...}

Prompts never see product IDs. A step that needs the model to point at
products gets short numbers (`[17, "title", {fields}]`) that code maps back to
real IDs; every other step gets the title (and fields) only.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter, defaultdict
from pathlib import Path


TAXONOMY_FIELDS = (
    "analytic_super_category",
    "analytic_category",
    "analytic_sub_category",
    "analytic_vertical",
)
MISSING_TAXONOMY_VALUES = {"", "na", "n/a", "null", "none", "(unmapped)"}
MISSING_FIELD_VALUES = MISSING_TAXONOMY_VALUES | {"nan", "-", "no data", "not available", "not applicable"}


class CatalogError(ValueError):
    pass


def _text(value):
    return str(value or "").strip()


def _valid(value):
    return _text(value).casefold() not in MISSING_TAXONOMY_VALUES


def _rank(seed, *parts):
    raw = "|".join(str(part) for part in (seed, *parts)).encode("utf-8")
    return int(hashlib.sha256(raw).hexdigest(), 16)


def _shelf(taxonomy):
    """Category > sub-category > vertical, the shelf a product sits on."""
    return " > ".join(value if _valid(value) else "(none)" for value in taxonomy[1:])


def _says(title, value):
    """True when the title contains the value as whole words ("Men" is not in "Compartment", "3" not in "35")."""
    return re.search(r"(?<!\w)" + re.escape(value.casefold()) + r"(?!\w)", title.casefold()) is not None


def product_fields(row, title, fields, max_chars):
    """The listed catalog fields this product has a value for, unless the title already says it."""
    output = {}
    for field in fields:
        value = " ".join(_text(row.get(field)).split())
        if value.casefold() in MISSING_FIELD_VALUES or _says(title, value):
            continue
        output[field] = value[:max_chars]
    return output


def prompt_sample(samples, numbered):
    """Products for a prompt, and the number -> product ID map.

    numbered=True gives `[number, title]`; otherwise the title alone. A product
    with catalog fields gets them appended: `[number, title, {fields}]` or
    `[title, {fields}]`.
    """
    output, ids = {}, {}
    for shelf, products in samples.items():
        rows = []
        for product_id, title, *fields in products:
            if numbered:
                ids[len(ids) + 1] = product_id
                rows.append([len(ids), title, *fields])
            else:
                rows.append([title, *fields] if fields else title)
        output[shelf] = rows
    return output, ids


def cited_product_ids(numbers, ids, strict=False):
    """Real product IDs for the product numbers a model cited.

    Unknown numbers are dropped, or raise ValueError when `strict`.
    """
    output = set()
    for value in numbers or []:
        try:
            output.add(ids[int(str(value).strip())])
        except (KeyError, ValueError):
            if strict:
                raise ValueError(f"cited product {value!r} is not in the sample") from None
    return sorted(output)


def _title_key(title):
    """A title without numbers or punctuation: colour and size variants match."""
    return " ".join(re.sub(r"[\W\d_]+", " ", title.casefold()).split()) or title


def _brand(row, title):
    """The brand column, or the first word of the title when it is blank."""
    return _text(row.get("brand")).casefold() or title.split()[0].casefold()


def _deal(queues, limit):
    """Round robin: the first item of every queue, then the second, ... up to `limit`."""
    output, depth = [], 0
    while len(output) < limit and any(depth < len(queue) for queue in queues):
        for queue in queues:
            if depth < len(queue) and len(output) < limit:
                output.append(queue[depth])
        depth += 1
    return output


class _Sampler:
    """Example products for one group: distinct titles, brands and shelves take turns."""

    def __init__(self, limit, seed):
        self.limit, self.seed = limit, seed
        self.shelves = defaultdict(dict)  # shelf -> title key -> (rank, id, title, brand, fields)

    def add(self, group, shelf, product_id, title, brand, fields):
        item = (_rank(self.seed, group, product_id), product_id, title, brand, fields)
        titles, key = self.shelves[shelf], _title_key(title)
        if key not in titles or item < titles[key]:
            titles[key] = item

    def _shelf_order(self, items):
        by_brand = defaultdict(list)
        for item in sorted(items):
            by_brand[item[3]].append(item)
        return _deal(sorted(by_brand.values(), key=lambda queue: queue[0]), self.limit)

    def samples(self, group):
        queues = [
            [(shelf, item) for item in self._shelf_order(titles.values())]
            for shelf, titles in sorted(
                self.shelves.items(), key=lambda pair: _rank(self.seed, group, pair[0])
            )
        ]
        output = defaultdict(list)
        for shelf, item in _deal(queues, self.limit):
            output[shelf].append([item[1], item[2], item[4]] if item[4] else [item[1], item[2]])
        return {shelf: output[shelf] for shelf in sorted(output)}


def cut_path(path):
    """A cut path as a tuple. Write a list instead of a string when a value contains "/"."""
    parts = path if isinstance(path, list) else str(path).strip("/").split("/")
    return tuple(str(part).strip() for part in parts if str(part).strip())


def cut_context(cut, numbered):
    """The part of a cut a prompt needs, and the number -> product ID map."""
    sample, ids = prompt_sample(cut["sample_products"], numbered)
    context = {
        "cut_id": cut["cut_id"],
        "level": cut["level"],
        "product_count": cut["product_count"],
        "included_children": cut["included_children"],
        "sample_products": sample,
    }
    return context, ids


def _cut_key(taxonomy, paths):
    """The deepest cut path that matches this product, or None."""
    matches = [path for path in paths if path == taxonomy[: len(path)]]
    return max(matches, key=len) if matches else None


def _excluded_path(taxonomy, paths):
    """The excluded path that covers this product, or None."""
    return next((path for path in paths if path == taxonomy[: len(path)]), None)


def build_catalog_artifacts(catalog_path, settings, cut_paths=()):
    """Return (profiles, cuts, verticals, report, exclusions) for the whole catalog.

    `cut_paths` are the hand-picked cut paths (`inputs/mission_cuts.json`).
    """
    seed = int(settings.get("sample_seed", 17))
    profile_limit = int(settings.get("sample_products_per_super_category", 1000))
    cut_limit = int(settings.get("sample_products_per_cut", 200))
    max_title = int(settings.get("max_title_chars", 120))
    fields = [str(field) for field in settings.get("product_fields") or []]
    max_field = int(settings.get("max_field_chars", 60))
    min_vertical = int(settings.get("min_vertical_products", 20))
    paths = [path for path in map(cut_path, cut_paths) if path]
    skip_paths = [path for path in map(cut_path, settings.get("excluded_paths") or []) if path]
    if any(len(path) > len(TAXONOMY_FIELDS) for path in paths + skip_paths):
        raise CatalogError("cut paths and excluded paths have at most four taxonomy levels")
    repeated = sorted("/".join(path) for path, n in Counter(paths).items() if n > 1)
    if repeated:
        raise CatalogError(f"cut paths listed twice: {repeated}")

    profile_counts, profile_shelves = Counter(), defaultdict(Counter)
    profile_samples = defaultdict(lambda: _Sampler(profile_limit, seed))
    cut_counts, cut_children = Counter(), defaultdict(Counter)
    cut_samples = defaultdict(lambda: _Sampler(cut_limit, seed))
    vertical_counts, vertical_cut = Counter(), {}
    vertical_samples = defaultdict(lambda: _Sampler(cut_limit, seed))
    uncut, skipped_by_path = Counter(), Counter()
    seen, exclusions = set(), []
    report = Counter()

    def exclude(reason, product_id, title, taxonomy):
        report[reason] += 1
        exclusions.append(
            {
                "product_id": product_id or None,
                "product_title": title or None,
                "reason": reason,
                "taxonomy": dict(zip(TAXONOMY_FIELDS, taxonomy)),
            }
        )

    with Path(catalog_path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = sorted({"product_id", "product_title", *TAXONOMY_FIELDS} - set(reader.fieldnames or []))
        if missing:
            raise CatalogError(f"catalog is missing required columns: {missing}")
        absent_fields = sorted(set(fields) - set(reader.fieldnames or []))
        for row in reader:
            product_id, title = _text(row.get("product_id")), _text(row.get("product_title"))
            taxonomy = tuple(_text(row.get(field)) for field in TAXONOMY_FIELDS)
            super_category = taxonomy[0]
            if not product_id or not title:
                exclude("missing_id_or_title", product_id, title, taxonomy)
                continue
            if product_id in seen:
                exclude("duplicate_product_id", product_id, title, taxonomy)
                continue
            seen.add(product_id)
            if not all(_valid(value) for value in taxonomy):
                exclude("missing_taxonomy", product_id, title, taxonomy)
                continue
            skip = _excluded_path(taxonomy, skip_paths)
            if skip:
                skipped_by_path[skip] += 1
                exclude("excluded_path", product_id, title, taxonomy)
                continue

            brand = _brand(row, title)
            title, shelf = title[:max_title], _shelf(taxonomy)
            facts = product_fields(row, title, fields, max_field)
            profile_counts[super_category] += 1
            profile_shelves[super_category][shelf] += 1
            profile_samples[super_category].add(super_category, shelf, product_id, title, brand, facts)

            key = _cut_key(taxonomy, paths)
            if key is None:
                uncut[super_category] += 1
                exclude("no_mission_cut", product_id, title, taxonomy)
                continue
            cut_counts[key] += 1
            if len(key) < len(TAXONOMY_FIELDS):
                cut_children[key][taxonomy[len(key)]] += 1
            cut_samples[key].add("/".join(key), shelf, product_id, title, brand, facts)
            vertical_counts[taxonomy] += 1
            vertical_cut[taxonomy] = key
            vertical_samples[taxonomy].add("/".join(taxonomy), shelf, product_id, title, brand, facts)

    profiles = [
        {
            "super_category": name,
            "product_count": profile_counts[name],
            "shelf_counts": dict(profile_shelves[name].most_common()),
            "sample_products": profile_samples[name].samples(name),
        }
        for name in sorted(profile_counts)
    ]
    cuts = []
    for key in sorted(cut_counts):
        cut_id = "/".join(key)
        cuts.append(
            {
                "cut_id": cut_id,
                "level": TAXONOMY_FIELDS[len(key) - 1],
                "path": dict(zip(TAXONOMY_FIELDS, key)),
                "product_count": cut_counts[key],
                "included_children": dict(cut_children[key].most_common()),
                "sample_products": cut_samples[key].samples(cut_id),
            }
        )
    verticals = [
        {
            "vertical_id": "/".join(key),
            "cut_id": "/".join(vertical_cut[key]),
            "path": dict(zip(TAXONOMY_FIELDS, key)),
            "product_count": vertical_counts[key],
            "sample_products": vertical_samples[key].samples("/".join(key)),
        }
        for key in sorted(vertical_counts)
        if vertical_counts[key] >= min_vertical
    ]
    summary = {
        "catalog_path": str(catalog_path),
        "sample_seed": seed,
        "product_fields_not_in_catalog": absent_fields,
        "products": len(seen),
        "products_by_excluded_path": {"/".join(path): skipped_by_path[path] for path in skip_paths},
        "super_categories": len(profiles),
        "mission_cuts": len(cuts),
        "products_in_mission_cuts": sum(cut_counts.values()),
        "cut_paths_without_products": sorted("/".join(path) for path in set(paths) - set(cut_counts)),
        "products_without_a_cut_by_super_category": dict(uncut.most_common()),
        "verticals": len(verticals),
        "products_in_verticals": sum(row["product_count"] for row in verticals),
        "skipped": dict(sorted(report.items())),
    }
    return profiles, cuts, verticals, summary, exclusions
