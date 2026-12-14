# enrichment-agent

LLM calls of the Minutes product enrichment workflow, as one HTTP service. Each
call goes directly to the Qwen chat-completions URL (`llm.py`). The folder is
self-contained: it does not import the minutes-agent service code.

minutes-inference `lib/enrichment-util` (branch `enrichment_handover`) holds the
deterministic steps and calls these endpoints. The code is ported from
minutes-catalog-intel (`crawl/`, `v2/pipeline`). The prompts, guides, output
checks, and retries are unchanged.

## Files

| File | Content |
|---|---|
| `app.py` | FastAPI app and command line |
| `llm.py` | `QwenClient`: one POST to `<llm-url>/chat/completions` with the guide JSON schema as `response_format`, a response check, one repair request for invalid JSON, retries for transient HTTP errors |
| `prompts.py` | The prompts |
| `schemas.py` | Request, response, and guide models |
| `tasks.py` | One function for each endpoint |
| `recheck.py` | Grouped dimension recheck: groups, atomic follow-up, blind verifier |
| `data/product-dimension-reference.json` | Value explanations for the dimension description (for example `bilona`) |

## Run

```bash
cd enrichment-agent
pip install -r requirements.txt
python app.py --llm-url http://models.dev.internal/qwen/v1 --model Qwen3.6-35B-A3B --port 8092
```

`ENRICHMENT_LLM_URL` and `ENRICHMENT_LLM_MODEL` can replace the flags. Each LLM
request sends `X-Drivetrain-Priority: optimal`, `temperature` 0, and
`chat_template_kwargs.enable_thinking` false.

## Endpoints

| Endpoint | Request | Response |
|---|---|---|
| `POST /v1/llm/enrich/crawl/search-plan` | `product`, `fields`, `max_queries` | `queries` |
| `POST /v1/llm/enrich/crawl/passage-summary` | `product`, `fields`, `passages` | `highlights` (`passage_id`, verbatim `quote`) |
| `POST /v1/llm/enrich/crawl/product-fill` | `product`, `target_schema`, `context`, `catalog_context` | `data` (follows `target_schema`), `citations` |
| `POST /v1/llm/enrich/dimension-value-mapping` | `super_category`, `dimension`, `raw_values`, `approved_mission_values`, `product_examples` | `mappings` (`raw_value`, `mapped_value` or null) |
| `POST /v1/llm/enrich/dimension-recheck` | `product` (review packet), `questions` (atomic questions by key) | `answers` by question key, `sources`, `verification`, `technical_failures` |
| `POST /v1/llm/enrich/mission-membership` | `product`, `candidate_missions` (1 to 10) | `decisions` (`mission_id`, `include`, `reason`) |
| `POST /v1/llm/enrich/product-dimension-description` | `dimensions` (`dimension_id`, `values`, `dimension_description`) | `description` |
| `GET /health` | | task names, LLM URL, model |

A failed task returns HTTP 500 with the error in `detail`.

Rules that the tasks apply:

- Value mapping: the model can choose only an approved value. Claim-strength
  rules block `source_of_protein` to `high_protein` and similar mappings.
  Three invalid answers give HTTP 500. The caller then keeps the raw values.
- Recheck: the caller merges the answers with the earlier dimensions and the
  business rules.
- Missions: a group that fails four times is asked one mission at a time.
- Description: a Boolean dimension has the values `[true]`. A failed grouped
  answer is retried one value at a time.

## Tests

```bash
python -m unittest discover -s tests
```

A mock transport stands in for the Qwen URL. The tests make no network calls.
