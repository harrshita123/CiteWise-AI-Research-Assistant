"""Verifier quality against reviewed ground-truth labels (offline; no model calls).

Input: one or more labelled review files (review_dump.py output with "reviewer" labels added).
Reports, with explicit denominators, for the recorded verifier decisions and for the same decisions after the
deterministic assertion checks (app.services.assertion_checks) are applied:

  precision(Supported)  = verifier Supported and truly Supported / verifier Supported
  recall(Supported)     = verifier Supported and truly Supported / truly Supported (among all reviewed decisions)
  false acceptance      = kept (Supported or Partially supported) but truly Unsupported / kept
  overstated            = verifier Supported but truly only Partially supported / verifier Supported
  false rejection       = removed or Unsupported but truly Supported or Partially supported / removed or Unsupported

Labels are the reviewer's reading of the claim against its full cited passage. They are only as good as that
reviewer; re-run this script after correcting any label.
"""
import json, sys
from collections import Counter
sys.path.insert(0, __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "..", ".."))
from app.services.assertion_checks import assertion_issues, capped_status

KEPT = {"Supported", "Partially supported"}


def metrics(rows, key):
    sys_s = [r for r in rows if r[key] == "Supported"]
    true_s = [r for r in rows if r["reviewer"] == "Supported"]
    kept = [r for r in rows if r[key] in KEPT]
    rejected = [r for r in rows if r[key] not in KEPT]
    tp = [r for r in sys_s if r["reviewer"] == "Supported"]
    fa = [r for r in kept if r["reviewer"] == "Unsupported"]
    over = [r for r in sys_s if r["reviewer"] == "Partially supported"]
    fr = [r for r in rejected if r["reviewer"] in KEPT]
    frac = lambda a, b: f"{len(a)}/{len(b)} = {100 * len(a) / len(b):.1f}%" if b else "n/a (0)"
    return {"precision_supported": frac(tp, sys_s), "recall_supported": frac(tp, true_s), "false_acceptance": frac(fa, kept),
            "overstated_supported": frac(over, sys_s), "false_rejection": frac(fr, rejected),
            "confusion": dict(Counter(f"{r[key]} -> {r['reviewer']}" for r in rows))}


rows = []
for path in sys.argv[1:]:
    for r in json.load(open(path)):
        r = {**r, "set": path.rsplit("/", 1)[-1]}
        r["recorded"] = r["status"] if r["decision"] == "accepted" else "Unsupported"
        issues = assertion_issues(r["claim"], [r.get("quote") or ""], r.get("evidence") or [], r.get("profile") or "", r.get("authors") or "")
        r["checked"], r["check_reason"] = capped_status(r["recorded"], issues)
        if r.get("reason") == "paraphrase_partial_support":  # v12 rule: paraphrase-only support is not support
            r["checked"], r["check_reason"] = "Unsupported", "paraphrase_not_confirmed"
        r["issues"] = issues
        rows.append(r)
out = {"decisions": len(rows), "truth": dict(Counter(r["reviewer"] for r in rows)),
       "recorded_verifier": metrics(rows, "recorded"), "with_assertion_checks": metrics(rows, "checked")}
print(json.dumps(out, indent=1))
if "--changes" in sys.argv[0:1] or True:
    for r in rows:
        if r["checked"] != r["recorded"]:
            print(f"  {r['recorded']:>19} -> {r['checked']:<19} truth={r['reviewer']:<19} {r['check_reason']:<34} {r['claim'][:90]}")
