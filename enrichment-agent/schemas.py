"""Request and response models of the product enrichment tasks.

The minutes-inference enrichment module (``lib/enrichment-util``) calls these
endpoints. It owns the deterministic steps; this service owns the LLM calls.

The guide models (``ValueMappings``, ``Decisions``, ``DimensionDescriptionsOutput``)
keep the class names of minutes-catalog-intel v2. ``llm.py`` sends the class name
and the JSON schema to the model as ``response_format``.
"""

from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel, ConfigDict, Field


# ---------- Crawl ----------

class CrawlSearchPlanInput(BaseModel):
    product: Dict[str, Any] = Field(description="Public product identifiers: name, brand, variant, country, ...")
    fields: List[str] = Field(description="Crawl schema property names")
    max_queries: int = Field(ge=1, le=10, description="Maximum number of search queries")


class CrawlSearchPlanOutput(BaseModel):
    queries: List[str]


class CrawlPassageSummaryInput(BaseModel):
    product: Dict[str, Any]
    fields: List[str]
    passages: List[Dict[str, Any]] = Field(min_length=1, description="Ranked passages: id, url, title, text")


class CrawlHighlight(BaseModel):
    passage_id: str
    quote: str


class CrawlPassageSummaryOutput(BaseModel):
    highlights: List[CrawlHighlight]


class CrawlProductFillInput(BaseModel):
    product: Dict[str, Any]
    target_schema: Dict[str, Any] = Field(description="Super-category crawl JSON Schema (Draft 2020-12)")
    context: List[Dict[str, Any]] = Field(default_factory=list, description="Highlighted passages")
    catalog_context: Optional[Dict[str, Any]] = Field(default=None, description="Private catalog fields")


class CrawlProductFillOutput(BaseModel):
    data: Optional[Dict[str, Any]]
    citations: Dict[str, Any]


# ---------- Dimension values ----------

class DimensionValueMappingInput(BaseModel):
    super_category: str = Field(min_length=1)
    dimension: str = Field(min_length=1, description="Dimension ID")
    raw_values: List[str] = Field(min_length=1, max_length=50)
    approved_mission_values: List[str] = Field(min_length=1, description="Values that the model can choose")
    product_examples: Dict[str, List[Dict[str, Any]]] = Field(default_factory=dict,
                                                            description="Raw value to example products")


class ValueMapping(BaseModel):
    raw_value: str
    mapped_value: Optional[str]


class ValueMappings(BaseModel):
    """Guide for one batch of raw dimension values."""

    mappings: List[ValueMapping]


# ---------- Dimension recheck ----------

class DimensionRecheckInput(BaseModel):
    product: Dict[str, Any] = Field(description="Review packet: product_id, product_identity, product_description, "
                                                "catalog, crawl paragraphs")
    questions: Dict[str, Dict[str, Any]] = Field(min_length=1, description="Question key to atomic question")


class DimensionRecheckOutput(BaseModel):
    model_config = ConfigDict(extra="allow")

    product_id: str
    answers: Dict[str, Dict[str, Any]]
    sources: Dict[str, Dict[str, Any]]
    technical_failures: Dict[str, Any]
    verification: Dict[str, str] = Field(default_factory=dict)
    scan_followups: List[str] = Field(default_factory=list)
    attempts: List[Dict[str, Any]] = Field(default_factory=list)
    version: str


# ---------- Missions ----------

class MissionMembershipInput(BaseModel):
    product: Dict[str, Any] = Field(description="product_id, product_title, brand, type, analytic_path, "
                                                "product_description, qualified_dimensions")
    candidate_missions: List[Dict[str, Any]] = Field(min_length=1, max_length=10)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mission_id: str
    include: bool
    reason: str = Field(min_length=1)


class Decisions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decisions: List[Decision]



# ---------- Dimension description ----------

class ProductDimension(BaseModel):
    dimension_id: str = Field(min_length=1)
    values: List[Union[str, bool]] = Field(min_length=1, description="Selected values; [true] for a Boolean")
    dimension_description: str = ""


class ProductDimensionDescriptionInput(BaseModel):
    dimensions: List[ProductDimension] = Field(min_length=1)


class ProductDimensionDescriptionOutput(BaseModel):
    description: str


class DimensionSummarySentence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_indices: List[int] = Field(min_length=1)
    description: str = Field(min_length=1)


class DimensionDescriptionsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sentences: List[DimensionSummarySentence] = Field(min_length=1, max_length=4)
