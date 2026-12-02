"""Replay saved, labelled verifier decisions through the deterministic statement checks (no model call).

Measures "Supported" precision before and after the checks on saved claims, quotes and cited passages.
Usage: python benchmarks/studio_manuscript/harness/precision_replay.py [--show]
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from app.services.assertion_checks import assertion_issues, capped_status  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
RUNS = ROOT / "storage/e2e/benchmarks/2026-12-02_v12"
TRUTH = ROOT / "benchmarks/studio_manuscript/ground_truth"
SETS = [("design: sleep sample (30, rules calibrated here)", RUNS / "review-sleep-sample-labelled.json"),
        ("guard: urban sample (50, earlier design set)", RUNS / "review-v12-sample-labelled.json"),
        ("test: unseen Supported (41, labelled before the rules)", TRUTH / "unseen_supported_2026-12-03.json")]


def replay(item):
    if item["status"] != "Supported" or not item.get("quote"):
        return item["status"], None
    issues = assertion_issues(item["claim"], [item["quote"]], item.get("evidence") or [], item.get("profile", ""), "")
    return capped_status("Supported", issues)


def main(show=False):
    report = {}
    for name, path in SETS:
        if not path.exists():
            print(f"{name}: missing {path}")
            continue
        data = json.loads(path.read_text())
        items = data["items"] if isinstance(data, dict) else data
        if isinstance(data, dict) and "joins" in data:
            # Ground truth keeps claims and labels only; quotes and passages come from the saved (Git-ignored) run.
            saved = {(tag, row["claim"]): row for tag, rel in data["joins"].items() for row in json.loads((ROOT / rel).read_text())}
            items = [{**saved[(x["set"], x["claim"])], "reviewer": x["reviewer_label"]} for x in items]
        before = [x for x in items if x["status"] == "Supported"]
        after, changed = [], Counter()
        for x in before:
            status, reason = replay(x)
            if status == "Supported":
                after.append(x)
            else:
                changed[(x["reviewer"], status, reason)] += 1
                if show:
                    print(f"  lowered [{x['reviewer']}] -> {status} ({reason}): {x['claim'][:110]}")
        right_before = sum(x["reviewer"] == "Supported" for x in before)
        right_after = sum(x["reviewer"] == "Supported" for x in after)
        row = {"supported_before": len(before), "correct_before": right_before,
               "supported_after": len(after), "correct_after": right_after,
               "true_supported_lowered": right_before - right_after,
               "lowered": {f"{a} -> {b} ({c})": n for (a, b, c), n in changed.items()}}
        report[name] = row
        print(f"{name}\n  precision {right_before}/{len(before)} ({right_before / max(1, len(before)):.0%}) -> "
              f"{right_after}/{len(after)} ({right_after / max(1, len(after)):.0%}); correct statements lowered: "
              f"{right_before - right_after}")
    return report


if __name__ == "__main__":
    result = main("--show" in sys.argv)
    if "--json" in sys.argv:
        print(json.dumps(result, indent=1))
