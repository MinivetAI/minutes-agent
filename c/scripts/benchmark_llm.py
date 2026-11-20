#!/usr/bin/env python3
"""Measure latency and request throughput of the Minutes Agent's LLM endpoint."""

import argparse
import concurrent.futures
import json
import math
import os
import statistics
import time
import urllib.error
import urllib.request


DEFAULT_PROMPT = "Reply with a short greeting."


def percentile(values, percent):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = (len(ordered) - 1) * percent / 100
    lower = math.floor(index)
    upper = math.ceil(index)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] * (upper - index) + ordered[upper] * (index - lower)


TASK_REQUESTS = {
    "dimension_summary": (
        "/v1/llm/enrich/dimension-summary",
        {"dimensions": [
            {"key": "active_or_special_ingredient", "value": ["coconut_oil"]},
            {"key": "free_of_allergens", "value": ["lactose_free"]},
            {"key": "allergen_information", "value": ["milk"]},
            {"key": "which_ethical_animal_treatments_are_claimed", "value": ["cruelty_free"]},
            {"key": "label_indicating_free_from_which_unhealthy_ingredient", "value": ["paraben_free"]},
            {"key": "functionality", "value": ["diaper_rash"]},
            {"key": "flavour_variant", "value": ["mixed_fruit"]},
            {"key": "is_it_for_male_female_or_unisex", "value": ["unisex"]},
            {"key": "nutritional_claims", "value": ["high_protein", "high_calcium", "high_fibre"]},
            {"key": "instant_or_time_saving", "value": ["no_cook"]},
            {"key": "designed_for_which_life_stages", "value": ["infant"]},
            {"key": "material_has_which_safety_claim", "value": ["bpa_free"]},
            {"key": "different_form_of_product_compared_to_category", "value": ["sticker"]},
            {"key": "powered_or_automated", "value": ["touchless", "motion_sensing"]},
            {"key": "skin_hair_type", "value": ["dry", "combination"]},
        ]},
    ),
    "purchase_behavior_summary": (
        "/v1/llm/enrich/purchase-behavior-summary",
        {"verticals": [{"vertical": "Dairy", "products": [
            {"title": "Toned Milk 1 L", "type": "toned milk"},
            {"title": "Full Cream Milk 1 L", "type": "full cream milk"},
        ]}]},
    ),
}


def request_once(url, body, timeout, api_key=None):
    payload = json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read()
            status = response.status
        return (time.perf_counter() - started) * 1000, status, None
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", errors="replace").strip()
        detail = f"HTTP {error.code}"
        if body:
            detail += f": {body[:1500]}"
        return (time.perf_counter() - started) * 1000, error.code, detail
    except Exception as error:  # Report network and timeout failures with the run.
        return (time.perf_counter() - started) * 1000, None, str(error)


def run_benchmark(url, request_body, args, api_key, label, latency_scope=None):
    print(f"\nEndpoint: {url}")
    print(f"Mode: {args.mode} | {label} | warmup={args.warmup} | "
          f"requests={args.requests} | concurrency={args.concurrency}")
    for _ in range(args.warmup):
        _, status, error = request_once(url, request_body, args.timeout, api_key)
        if error or status is None or not 200 <= status < 300:
            print(f"Warmup failed ({status}): {error or 'request unsuccessful'}")
            return False

    results = []
    errors = []
    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(request_once, url, request_body, args.timeout, api_key)
                   for _ in range(args.requests)]
        for future in concurrent.futures.as_completed(futures):
            result = future.result()
            results.append(result)
            _, status, error = result
            if error or status is None or not 200 <= status < 300:
                errors.append(error or f"HTTP {status}")
    wall_seconds = time.perf_counter() - started

    successful_latencies = [lat for lat, status, error in results
                            if not error and status is not None and 200 <= status < 300]
    successful = len(successful_latencies)
    qps = successful / wall_seconds if wall_seconds else 0.0
    print("\nBenchmark report")
    print(f"  Successful requests: {successful}/{args.requests}")
    print(f"  Failed requests:     {len(errors)}")
    print(f"  Wall time:           {wall_seconds:.3f} s")
    print(f"  Successful QPS:      {qps:.3f} requests/s")
    if latency_scope:
        print(f"  Latency scope:       {latency_scope}")
    if successful_latencies:
        print(f"  Latency (success):   avg {statistics.mean(successful_latencies):.1f} ms | "
              f"p50 {percentile(successful_latencies, 50):.1f} ms | "
              f"p90 {percentile(successful_latencies, 90):.1f} ms | "
              f"p95 {percentile(successful_latencies, 95):.1f} ms | "
              f"p99 {percentile(successful_latencies, 99):.1f} ms | "
              f"min {min(successful_latencies):.1f} ms | max {max(successful_latencies):.1f} ms")
    else:
        print("  Latency (success):   unavailable (no successful requests)")
    if errors:
        print("  First errors:")
        for error in errors[:5]:
            print(f"    - {error}")
    return not errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("agent-task", "direct-llm"), default="agent-task",
                        help="Benchmark a real Minutes Agent task (default) or the raw model endpoint")
    parser.add_argument("--base-url", help="Agent URL in agent-task mode; OpenAI-compatible API base URL in direct-llm mode")
    parser.add_argument("--task", choices=("both", *TASK_REQUESTS), default="both",
                        help="Minutes Agent task(s) to benchmark (agent-task mode; default: both)")
    parser.add_argument("--model", default=os.getenv("MINUTES_AGENT_MODEL", "Qwen35"))
    parser.add_argument("--api-key", default=os.getenv("MINUTES_AGENT_API_KEY") or
                        os.getenv("OPENAI_API_KEY") or os.getenv("VLLM_API_KEY"))
    parser.add_argument("--requests", type=int, default=50, help="Measured requests, excluding warmup")
    parser.add_argument("--concurrency", type=int, default=1, help="Maximum in-flight requests")
    parser.add_argument("--warmup", type=int, default=2, help="Warmup requests, excluded from metrics")
    parser.add_argument("--max-tokens", type=int, default=64)
    parser.add_argument("--timeout", type=float, default=300, help="Per-request timeout in seconds")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT, help="Prompt for direct-llm mode")
    args = parser.parse_args()

    if args.requests < 1 or args.concurrency < 1 or args.warmup < 0:
        parser.error("--requests and --concurrency must be positive; --warmup cannot be negative")
    if args.mode == "agent-task":
        base_url = (args.base_url or os.getenv("MINUTES_AGENT_URL", "http://localhost:8067")).rstrip("/")
        api_key = None
        selected_tasks = tuple(TASK_REQUESTS) if args.task == "both" else (args.task,)
        outcomes = []
        for task in selected_tasks:
            path, request_body = TASK_REQUESTS[task]
            outcomes.append(run_benchmark(
                base_url + path, request_body, args, api_key, f"Task: {task}",
                latency_scope="full agent task request (includes agent overhead)",
            ))
        return 0 if all(outcomes) else 1
    else:
        base_url = (args.base_url or os.getenv("MINUTES_AGENT_VLLM_URL", "http://localhost:8000/v1")).rstrip("/")
        url = base_url if base_url.endswith("/chat/completions") else base_url + "/chat/completions"
        request_body = {
            "model": args.model,
            "messages": [{"role": "user", "content": args.prompt}],
            "max_tokens": args.max_tokens,
            "stream": False,
        }
        api_key = args.api_key
    return 0 if run_benchmark(url, request_body, args, api_key, f"Model: {args.model}") else 1


if __name__ == "__main__":
    raise SystemExit(main())
