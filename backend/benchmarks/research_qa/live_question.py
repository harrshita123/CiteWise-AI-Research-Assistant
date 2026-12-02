"""One live Research Q&A request against the isolated local API (local model only; no paid provider).

python benchmarks/research_qa/live_question.py --api http://127.0.0.1:8031 --out result.json ask <paper_id> "<question>"
python benchmarks/research_qa/live_question.py --api http://127.0.0.1:8031 --out result.json compare <paper_id> <paper_id> -- "<question>"
"""
import argparse, json, time

import requests

parser = argparse.ArgumentParser()
parser.add_argument("--api", required=True)
parser.add_argument("--out", required=True)
parser.add_argument("--email", default="browser-new@example.com")
parser.add_argument("mode", choices=["ask", "compare"])
parser.add_argument("rest", nargs="+")
args = parser.parse_args()
session = requests.Session()
session.headers["Origin"] = "http://localhost:5191"
session.post(args.api + "/api/v1/auth/login", json={"email": args.email, "password": "local-e2e-password"}).raise_for_status()
if args.mode == "ask":
    paper, question = args.rest
    path, body = "/api/v1/research/ask", {"paper_id": paper, "question": question}
else:
    question = args.rest[-1]
    path, body = "/api/v1/research/compare", {"paper_ids": args.rest[:-1], "question": question}
started = time.monotonic()
response = session.post(args.api + path, json=body, timeout=3600)
result = {"_http_status": response.status_code, "_seconds": round(time.monotonic() - started, 1), **(response.json() if response.content else {})}
json.dump(result, open(args.out, "w"), indent=1, ensure_ascii=False)
print(json.dumps({key: result.get(key) for key in ("_http_status", "_seconds", "status", "model_calls", "verification_status")}))
print(result.get("answer"))
