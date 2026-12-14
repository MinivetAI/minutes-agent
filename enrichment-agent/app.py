"""Enrichment agent: HTTP endpoints for the LLM calls of product enrichment.

Each endpoint validates the request, runs one task from ``tasks.py``, and calls
the Qwen chat-completions URL directly through ``llm.QwenClient``.

Run from this folder:
    python app.py --llm-url http://models.dev.internal/qwen/v1 --model Qwen3.6-35B-A3B --port 8092
"""

import argparse
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

import tasks
from llm import QWEN_MODEL, QWEN_URL, QwenClient
from schemas import (
    CrawlPassageSummaryInput,
    CrawlPassageSummaryOutput,
    CrawlProductFillInput,
    CrawlProductFillOutput,
    CrawlSearchPlanInput,
    CrawlSearchPlanOutput,
    Decisions,
    DimensionRecheckInput,
    DimensionRecheckOutput,
    DimensionValueMappingInput,
    MissionMembershipInput,
    ProductDimensionDescriptionInput,
    ProductDimensionDescriptionOutput,
    ValueMappings,
)

LOGGER = logging.getLogger(__name__)

# Task name: (endpoint, request model, response model, task function).
ENDPOINTS = {
    "crawl_search_plan": ("/v1/llm/enrich/crawl/search-plan", CrawlSearchPlanInput, CrawlSearchPlanOutput,
                          tasks.crawl_search_plan),
    "crawl_passage_summary": ("/v1/llm/enrich/crawl/passage-summary", CrawlPassageSummaryInput,
                              CrawlPassageSummaryOutput, tasks.crawl_passage_summary),
    "crawl_product_fill": ("/v1/llm/enrich/crawl/product-fill", CrawlProductFillInput, CrawlProductFillOutput,
                           tasks.crawl_product_fill),
    "dimension_value_mapping": ("/v1/llm/enrich/dimension-value-mapping", DimensionValueMappingInput, ValueMappings,
                                tasks.map_dimension_values),
    "dimension_recheck": ("/v1/llm/enrich/dimension-recheck", DimensionRecheckInput, DimensionRecheckOutput,
                          tasks.recheck_dimensions),
    "mission_membership": ("/v1/llm/enrich/mission-membership", MissionMembershipInput, Decisions,
                           tasks.decide_missions),
    "product_dimension_description": ("/v1/llm/enrich/product-dimension-description",
                                      ProductDimensionDescriptionInput, ProductDimensionDescriptionOutput,
                                      tasks.describe_product_dimensions),
}


def create_app(llm: QwenClient) -> FastAPI:
    """Inputs: the shared LLM client. Outputs: the FastAPI app with every enrichment endpoint."""

    @asynccontextmanager
    async def lifespan(_app):
        yield
        await llm.close()

    app = FastAPI(title="Minutes Enrichment Agent", version="0.1.0", lifespan=lifespan,
                  description="LLM calls of the Minutes product enrichment workflow")

    def add_endpoint(name, path, request_model, response_model, run):
        async def endpoint(request: request_model):
            try:
                return await run(llm, request.model_dump())
            except Exception as exc:
                LOGGER.exception("Task %s failed: %s", name, exc)
                raise HTTPException(status_code=500, detail=f"Error in {name}: {exc}")

        endpoint.__name__ = f"{name}_endpoint"
        app.post(path, response_model=response_model, name=name)(endpoint)

    for name, (path, request_model, response_model, run) in ENDPOINTS.items():
        add_endpoint(name, path, request_model, response_model, run)

    @app.get("/health")
    async def health():
        return {"status": "healthy", "tasks": list(ENDPOINTS), "llm_url": llm.url, "model": llm.model}

    return app


def parse_args():
    parser = argparse.ArgumentParser(description="Minutes enrichment agent")
    parser.add_argument("--llm-url", default=os.getenv("ENRICHMENT_LLM_URL", QWEN_URL),
                        help="OpenAI-compatible base URL; the client posts to <url>/chat/completions")
    parser.add_argument("--model", default=os.getenv("ENRICHMENT_LLM_MODEL", QWEN_MODEL))
    parser.add_argument("--max-concurrent", type=int, default=64, help="Concurrent LLM requests")
    parser.add_argument("--timeout", type=float, default=300, help="Seconds for one LLM request")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8092)
    return parser.parse_args()


if __name__ == "__main__":
    import uvicorn

    args = parse_args()
    client = QwenClient(args.llm_url, args.model, max_concurrent=args.max_concurrent, timeout=args.timeout)
    uvicorn.run(create_app(client), host=args.host, port=args.port)
