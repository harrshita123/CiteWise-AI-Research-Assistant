"""Reproduce the PDF upload smoke check from backend with PYTHONPATH=.:tests."""
import asyncio
import hashlib
import json
from pathlib import Path

import requests

from app.services.identity_worker import process_one
from app.services.paper_discovery import AcademicClient, PaperDiscoveryService
from app.services.publication_metadata import names_agree, normalized_title
from benchmarks.publication_holdout.check import Metadata
from test_papers import PaperApiTests

CASES = [
    ("Engineering preprint", "https://arxiv.org/abs/1704.04861", "https://arxiv.org/pdf/1704.04861",
     "arxiv_id", "1704.04861"),
    ("Qualitative health journal", "https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0279354",
     "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0279354&type=printable",
     "doi", "10.1371/journal.pone.0279354"),
    ("Conference paper", "https://aclanthology.org/2021.acl-long.298/",
     "https://aclanthology.org/2021.acl-long.298.pdf", None, None),
]


class CapturedDiscovery(PaperDiscoveryService):
    def __init__(self):
        super().__init__(AcademicClient())
        self.evidence = []

    def search(self, query, offset, limit):
        result = super().search(query, offset, limit)
        self.evidence.append({"query": query, "candidates": [r["id"] for r in result["results"]],
                              "provider_errors": result["provider_errors"]})
        return result


def main():
    api = PaperApiTests()
    api.setUp()
    search = CapturedDiscovery()
    rows = []
    try:
        for name, reference, url, key, expected in CASES:
            row = {"case": name, "source": reference, "pdf": url}
            try:
                landing = requests.get(reference, timeout=18)
                landing.raise_for_status()
                official = Metadata()
                official.feed(landing.text)
                pdf = requests.get(url, timeout=25)
                pdf.raise_for_status()
                if not pdf.content.startswith(b"%PDF-"):
                    raise ValueError("source did not return PDF bytes")
                row["sha256"] = hashlib.sha256(pdf.content).hexdigest()
                response = api.upload(pdf.content, name + ".pdf")
                row["upload_status"] = response.status_code
                if response.status_code != 201:
                    row["error"] = response.json().get("detail")
                    rows.append(row)
                    continue
                payload = response.json()
                meta = payload.get("extracted_metadata") or {}
                official_names = official.meta.get("citation_author", [])
                official_title = next(iter(official.meta.get("citation_title", [])), "")
                row.update(
                    local={**meta, "abstract": bool(meta.get("abstract"))},
                    title_matches=bool(official_title and normalized_title(official_title) == normalized_title(meta.get("title") or "")),
                    author_matches=sum(any(names_agree(author, official_name) for official_name in official_names)
                                       for author in (meta.get("authors") or [])),
                )
                paper_id = payload["paper"]["id"]
                if key:
                    search.evidence.clear()
                    # Isolate this job from any extraction-only upload in the fixture.
                    for record in api.repository.papers.values():
                        if record["_id"] != paper_id and record.get("publication_identity", {}).get("status") == "pending":
                            record["publication_identity"]["status"] = "not_verified"
                    asyncio.run(process_one(api.repository, search))
                    row["retrieval"] = list(search.evidence)
                path = f"/api/v1/papers/{paper_id}?include_chunks=false"
                document = api.client.get(path).json()
                row["reopened_with_same_metadata"] = document["extracted_metadata"] == meta
                if key:
                    identity = document["paper"]["publication_identity"]
                    row["verification"] = identity
                    matched = identity.get(key) or ""
                    row["correct_identity"] = (
                        identity["status"] in {"verified_published", "verified_preprint"}
                        and (matched == expected or key == "arxiv_id" and matched.startswith(expected + "v")))
                api.user_id = "another-owner"
                row["other_owner_status"] = api.client.get(path).status_code
                api.user_id = "alice"
            except (requests.RequestException, RuntimeError, ValueError, KeyError) as exc:
                row["error"] = str(exc)[:250]
            rows.append(row)
            print(name, row.get("upload_status"), row.get("verification", {}).get("status"), row.get("error"), flush=True)
    finally:
        api.doCleanups()
    Path(__file__).with_name("results.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
