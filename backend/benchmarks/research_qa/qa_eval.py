"""Research Q&A evaluation against an isolated API (local testing only; no external search).

python qa_eval.py --api http://127.0.0.1:8031 --email <user> --questions questions_2026-12.json --out results.json
Records each answer, its status, cited pages and quotes, claim verdicts and latency. Correctness and citation
accuracy are judged afterwards by a reviewer; this script does not score them."""
import argparse, json, time
import requests

parser = argparse.ArgumentParser()
parser.add_argument("--api", required=True)
parser.add_argument("--email", required=True)
parser.add_argument("--questions", required=True)
parser.add_argument("--out", required=True)
args = parser.parse_args()
spec = json.load(open(args.questions))
session = requests.Session()
session.headers["Origin"] = "http://localhost:5180"
def login():
    session.post(args.api + "/api/v1/auth/login", json={"email": args.email, "password": "local-e2e-password"}).raise_for_status()
login()
papers = session.get(args.api + "/api/v1/papers").json()
papers = papers.get("papers", papers) if isinstance(papers, dict) else papers
ids = {}
for key, name in spec["papers"].items():
    match = next((row for row in papers if name.casefold() in (row.get("filename") or row.get("title") or "").casefold()), None)
    ids[key] = match and (match.get("id") or match.get("_id"))
results = []
for item in spec["questions"]:
    if not ids.get(item["paper"]):
        results.append({**item, "error": "paper_not_found"})
        continue
    started = time.time()
    ask = lambda: session.post(args.api + "/api/v1/research/ask", json={"paper_id": ids[item["paper"]], "question": item["question"],
                                                                        "allow_external": False}, timeout=900)
    response = ask()
    if response.status_code == 401:  # the session expired during a long run: sign in again and ask once more
        login(); started = time.time(); response = ask()
    elapsed = round(time.time() - started, 1)
    body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {"raw": response.text[:300]}
    results.append({**item, "http": response.status_code, "seconds": elapsed, "status": body.get("status"),
                    "answer": body.get("answer"), "verification_status": body.get("verification_status"),
                    "answer_state": body.get("answer_state"),
                    "sources": [{"page": s.get("page_number") or s.get("page"), "quote": (s.get("highlight_text") or "")[:300]}
                                for s in body.get("sources", [])],
                    "claims": [{"text": c.get("text", "")[:200], "status": c.get("status")} for c in body.get("claims", [])],
                    "trace": body.get("search_trace")})
    print(json.dumps({k: results[-1].get(k) for k in ("id", "http", "seconds", "status", "verification_status")}), flush=True)
json.dump({"papers": ids, "results": results}, open(args.out, "w"), indent=1)
