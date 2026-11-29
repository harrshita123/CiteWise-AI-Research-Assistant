"""Download the CC-BY sample article used by demo mode and some tests.

The PDF is not committed to git. Run from backend/: python -m scripts.fetch_fixtures
Attribution and license: app/fixtures/NEVES-2022.md
"""
import hashlib
import sys

import requests

from app.services.demo_research import SAMPLE_PDF, SAMPLE_SHA256

URL = "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0277935&type=printable"


def main() -> int:
    if SAMPLE_PDF.exists() and hashlib.sha256(SAMPLE_PDF.read_bytes()).hexdigest() == SAMPLE_SHA256:
        print(f"ok: {SAMPLE_PDF} already present")
        return 0
    response = requests.get(URL, timeout=60, headers={"User-Agent": "CiteWise fixture fetcher"})
    response.raise_for_status()
    digest = hashlib.sha256(response.content).hexdigest()
    if digest != SAMPLE_SHA256:
        print(f"error: SHA-256 mismatch ({digest}); publisher file changed", file=sys.stderr)
        return 1
    SAMPLE_PDF.parent.mkdir(parents=True, exist_ok=True)
    SAMPLE_PDF.write_bytes(response.content)
    print(f"ok: wrote {SAMPLE_PDF}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
