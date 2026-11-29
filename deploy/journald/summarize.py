"""Summarize CiteWise request and provider events from journalctl -o cat."""
import json
import sys
from collections import Counter, defaultdict
from math import ceil, isfinite


def summarize(lines):
    durations = []
    request_count = 0
    server_errors = 0
    models = defaultdict(Counter)
    for line in lines:
        _, separator, payload = line.partition("{")
        if not separator:
            continue
        try:
            record = json.loads(separator + payload)
        except ValueError:
            continue
        name = record.get("event")
        status = record.get("status")
        if name == "http_request" and type(status) is int:
            request_count += 1
            server_errors += 500 <= status < 600
            duration = record.get("duration_ms")
            if isinstance(duration, (int, float)) and isfinite(duration) and duration >= 0:
                durations.append(duration)
        if name not in {"openrouter_attempt", "openrouter_outcome"}:
            continue
        model = record.get("model")
        if not isinstance(model, str):
            continue
        counts = models[model]
        if name == "openrouter_attempt":
            counts["attempts"] += 1
            if type(status) is int and status >= 400:
                counts[f"http_{status}"] += 1
            elif record.get("limit_source"):
                counts["policy_or_quota_blocks"] += 1
            elif record.get("outcome") == "failed":
                counts["dispatch_errors"] += 1
        elif record.get("outcome") in {"output_limit", "malformed_response"}:
            counts[record["outcome"]] += 1

    durations.sort()
    latency = {
        f"p{percent}": durations[ceil(len(durations) * percent / 100) - 1] if durations else None
        for percent in (50, 95)
    }
    return {
        "requests": request_count,
        "server_errors": server_errors,
        "server_error_rate": server_errors / request_count if request_count else None,
        "latency_ms": latency,
        "openrouter": models,
    }


if __name__ == "__main__":
    print(json.dumps(summarize(sys.stdin), indent=2, sort_keys=True))
