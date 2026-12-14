"""Tests for the enrichment agent. A mock transport stands in for the Qwen URL.

Run from the enrichment-agent folder: python -m unittest discover -s tests
"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import tasks  # noqa: E402
from app import create_app  # noqa: E402
from llm import LLMError, LLMResponseError, QwenClient  # noqa: E402
from recheck import make_groups, make_sources, named_in_text, review_groups, review_product  # noqa: E402


async def no_sleep(_seconds):
    return None


def qwen(answer, calls=None, *, status=200, finish_reason="stop"):
    """Inputs: ``answer(system, user)`` that returns the JSON answer. Outputs: a
    QwenClient on a mock transport. Each request body goes to ``calls``."""
    calls = [] if calls is None else calls

    def route(request):
        body = json.loads(request.content)
        calls.append({"body": body, "headers": dict(request.headers), "url": str(request.url)})
        if status != 200:
            return httpx.Response(status, text="error")
        system, user = body["messages"][0]["content"], body["messages"][1]["content"]
        content = json.dumps(answer(system, user))
        return httpx.Response(200, json={"choices": [{"message": {"content": content},
                                                      "finish_reason": finish_reason}], "model": "fake"})
    client = QwenClient("http://qwen/v1", "fake-model", backoff=0, transport=httpx.MockTransport(route))
    client.calls = calls
    return client


def question(dimension_id, value, *, is_boolean=False, definition="Definition."):
    return {"dimension_id": dimension_id, "value": value, "is_boolean": is_boolean, "definition": definition,
            "value_label": value.replace("_", " ") if value else None, "value_definition": None,
            "allow_observable_form": False, "aliases": []}


def questions():
    return {"q0000": question("flavour", "apple"), "q0001": question("flavour", "cola"),
            "q0002": question("flavour", "ginger"), "q0003": question("ingredient", "caffeine"),
            "q0004": question("organic", None, is_boolean=True)}


def packet():
    return {"product_id": "test", "product_identity": {"product_title": "Ready to serve apple drink"},
            "product_description": "Ready to serve. Apple flavour. Contains no caffeine.", "crawl": {}}


class ScriptedAsk:
    """Recheck ``ask``: scripted group answers, unknown follow-ups, fixed verdicts."""

    def __init__(self, script, verdict="yes"):
        self.script, self.verdict, self.calls = script, verdict, []

    async def __call__(self, instruction, guide, payload):
        data = json.loads(payload)
        self.calls.append(data)
        if "groups" in data:
            step = self.script.pop(0) if self.script else {}
            response = {k: step.get(k, {"source_id": "none", "quote": "", "answer": "unknown"}
                                 if "approved_values" not in g
                                 else {"selected": [], "contradicted": [], "status": "unknown"})
                        for k, g in data["groups"].items()}
        elif "questions" in data:
            response = {k: {"source_id": "none", "quote": "", "answer": "unknown"} for k in data["questions"]}
        else:
            response = {k: self.verdict for k in data}
        return guide.model_validate(response)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_body_headers_and_repair(self):
        answers = [{"decisions": "wrong"}, {"decisions": []}]
        client = qwen(lambda s, u: answers.pop(0))
        result = await client.complete("Decide.", tasks.Decisions, '{"x": 1}', max_tokens=50)
        self.assertEqual(result.decisions, [])
        first = client.calls[0]
        self.assertEqual(first["url"], "http://qwen/v1/chat/completions")
        self.assertEqual(first["headers"]["x-drivetrain-priority"], "optimal")
        self.assertEqual(first["body"]["response_format"]["json_schema"]["name"], "Decisions")
        self.assertEqual(first["body"]["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual((first["body"]["model"], first["body"]["max_tokens"]), ("fake-model", 50))
        self.assertEqual(len(client.calls[1]["body"]["messages"]), 4)
        await client.close()

    async def test_errors(self):
        client = qwen(lambda s, u: {}, status=503)
        with self.assertRaisesRegex(LLMError, "HTTP 503"):
            await client.complete("x", tasks.Decisions, "{}", max_tokens=10)
        self.assertEqual(len(client.calls), 4)
        client = qwen(lambda s, u: {"decisions": []}, finish_reason="length")
        with self.assertRaisesRegex(LLMResponseError, "incomplete"):
            await client.complete("x", tasks.Decisions, "{}", max_tokens=10)


class RecheckTests(unittest.TestCase):
    def test_one_group_per_dimension(self):
        groups = make_groups(questions())
        self.assertEqual([g["dimension_id"] for g in groups.values()], ["flavour", "ingredient", "organic"])
        self.assertEqual(list(groups["g000"]["keys"]), ["apple", "cola", "ginger"])

    def test_array_answers_expand_to_atomic_keys(self):
        script = [{"g000": {"selected": [{"value": "apple", "source_id": "s001", "quote": "Apple flavour."}],
                            "contradicted": [], "status": "applies"},
                   "g001": {"selected": [], "contradicted": [{"value": "caffeine", "source_id": "s001",
                                                              "quote": "Contains no caffeine."}],
                            "status": "not_applicable"}}]
        result = asyncio.run(review_groups(ScriptedAsk(script), packet(), questions()))
        by_value = {questions()[k]["value"]: a["answer"] for k, a in result["answers"].items()}
        self.assertEqual(by_value, {"apple": "yes", "cola": "unknown", "ginger": "unknown", "caffeine": "no",
                                    None: "unknown"})
        self.assertEqual(result["technical_failures"], {})

    def test_only_invalid_group_is_repaired(self):
        bad = {"g000": {"selected": [{"value": "apple", "source_id": "s001", "quote": "invented quote"}],
                        "contradicted": [], "status": "applies"}}
        good = {"g000": {"selected": [{"value": "apple", "source_id": "s001", "quote": "Apple flavour."}],
                         "contradicted": [], "status": "applies"}}
        ask = ScriptedAsk([bad, good])
        result = asyncio.run(review_groups(ask, packet(), questions()))
        self.assertEqual(set(ask.calls[1]["groups"]), {"g000"})
        self.assertIn("g000", ask.calls[1]["correction_feedback"])
        self.assertEqual(result["answers"]["q0000"]["answer"], "yes")

    def test_named_value_follow_up_and_blind_verifier(self):
        self.assertTrue(named_in_text(questions()["q0000"], make_sources(packet())))
        result = asyncio.run(review_product(ScriptedAsk([], verdict="no"), packet(), questions()))
        self.assertEqual(result["scan_followups"], ["q0000", "q0003"])

        script = [{"g001": {"selected": [], "contradicted": [{"value": "caffeine", "source_id": "s001",
                                                              "quote": "Contains no caffeine."}],
                            "status": "not_applicable"}}]
        ask = ScriptedAsk(script, verdict="insufficient")
        result = asyncio.run(review_product(ask, packet(), questions()))
        verifier = [call for call in ask.calls if "groups" not in call and "questions" not in call]
        self.assertNotIn("answer", verifier[0]["q0003"])
        self.assertEqual(result["answers"]["q0003"]["answer"], "unknown")
        self.assertEqual(result["answers"]["q0003"]["proposed_answer"], "no")


class ValueMappingTests(unittest.IsolatedAsyncioTestCase):
    def request(self, raw_values):
        return {"super_category": "FoodAndNutrition", "dimension": "nutritional_claims", "raw_values": raw_values,
                "approved_mission_values": ["high_protein", "high_fibre"], "product_examples": {}}

    async def test_mappings_follow_request_order(self):
        def answer(_system, user):
            raws = json.loads(user)["raw_values"]
            return {"mappings": [{"raw_value": raw, "mapped_value": "high_fibre" if raw == "high_fiber" else None}
                                 for raw in reversed(raws)]}
        result = await tasks.map_dimension_values(qwen(answer), self.request(["high_fiber", "tasty"]))
        self.assertEqual([m.model_dump() for m in result.mappings],
                         [{"raw_value": "high_fiber", "mapped_value": "high_fibre"},
                          {"raw_value": "tasty", "mapped_value": None}])

    async def test_claim_strength_rule_blocks_the_mapping(self):
        client = qwen(lambda s, u: {"mappings": [{"raw_value": "source_of_protein", "mapped_value": "high_protein"}]})
        with mock.patch("tasks.asyncio.sleep", no_sleep):
            with self.assertRaisesRegex(ValueError, "Claim-strength"):
                await tasks.map_dimension_values(client, self.request(["source_of_protein"]))


class MissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_group_is_asked_one_mission_at_a_time(self):
        def answer(_system, user):
            missions = json.loads(user)["candidate_missions"]
            return {"decisions": [{"mission_id": missions[0]["mission_id"], "include": True, "reason": " Cola. "}]}
        client = qwen(answer)
        request = {"product": {"product_id": "p1"}, "candidate_missions": [{"mission_id": "a"}, {"mission_id": "b"}]}
        with mock.patch("tasks.asyncio.sleep", no_sleep):
            result = await tasks.decide_missions(client, request)
        self.assertEqual([(d.mission_id, d.reason) for d in result.decisions], [("a", "Cola."), ("b", "Cola.")])
        self.assertEqual(len(client.calls), 4 + 2)


class CrawlTests(unittest.IsolatedAsyncioTestCase):
    SCHEMA = {"type": "object", "properties": {"product_paragraph": {"type": "string"},
                                               "dimensions": {"$ref": "#/$defs/dims"}},
              "required": ["product_paragraph", "dimensions"], "additionalProperties": False,
              "$defs": {"dims": {"type": "object", "properties": {"organic": {"type": "boolean"}},
                                 "required": ["organic"], "additionalProperties": False}}}

    def request(self):
        return {"product": {"name": "Cola"}, "target_schema": self.SCHEMA, "context": [], "catalog_context": None}

    async def test_fill_uses_the_schema_and_keeps_defs_in_scope(self):
        client = qwen(lambda s, u: {"data": {"product_paragraph": "Cola.", "dimensions": {"organic": True}},
                                    "citations": {}})
        result = await tasks.crawl_product_fill(client, self.request())
        self.assertEqual(result["data"]["dimensions"], {"organic": True})
        body = client.calls[0]["body"]
        payload = json.loads(body["messages"][1]["content"])
        self.assertNotIn("catalog_context", payload)
        self.assertEqual(payload["schema"], self.SCHEMA)
        self.assertIn("$defs", body["response_format"]["json_schema"]["schema"])
        self.assertEqual(body["max_tokens"], tasks.CRAWL_MAX_TOKENS)

    async def test_fill_rejects_data_outside_the_schema(self):
        client = qwen(lambda s, u: {"data": {"product_paragraph": "Cola.", "dimensions": {}}, "citations": {}})
        with self.assertRaises(LLMResponseError):
            await tasks.crawl_product_fill(client, self.request())

    async def test_search_plan_limits_the_query_count(self):
        client = qwen(lambda s, u: {"queries": ["a", "b", "c"]})
        with self.assertRaises(LLMResponseError):
            await tasks.crawl_search_plan(client, {"product": {}, "fields": [], "max_queries": 2})


class DescriptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_boolean_value_and_reference_explanation(self):
        client = qwen(lambda s, u: {"sentences": [{"input_indices": [0, 1],
                                                   "description": "Organic bilona ghee is traditional"}]})
        request = {"dimensions": [{"dimension_id": "organic", "values": [True], "dimension_description": "Organic."},
                                  {"dimension_id": "craft_processes", "values": ["bilona"],
                                   "dimension_description": ""}]}
        result = await tasks.describe_product_dimensions(client, request)
        self.assertEqual(result.description, "Organic bilona ghee is traditional.")
        user = client.calls[0]["body"]["messages"][1]["content"]
        self.assertIn("'selected_value': 'True'", user)
        self.assertIn("churning curd", user)


class AppTests(unittest.TestCase):
    def test_endpoint_and_error(self):
        def answer(_system, user):
            missions = json.loads(user)["candidate_missions"]
            return {"decisions": [{"mission_id": m["mission_id"], "include": False, "reason": "No."}
                                  for m in missions]}
        with TestClient(create_app(qwen(answer))) as client:
            self.assertEqual(len(client.get("/health").json()["tasks"]), 7)
            response = client.post("/v1/llm/enrich/mission-membership", json={
                "product": {"product_id": "p1"}, "candidate_missions": [{"mission_id": "m1"}]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"decisions": [{"mission_id": "m1", "include": False, "reason": "No."}]})
            self.assertEqual(client.post("/v1/llm/enrich/mission-membership", json={}).status_code, 422)


if __name__ == "__main__":
    unittest.main()
