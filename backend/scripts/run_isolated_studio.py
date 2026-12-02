"""Run the CiteWise API against an isolated local test environment.

For local end-to-end testing only. The process:
  * uses a loopback MongoDB database whose name must start with ``citewise_e2e_``;
  * stores Chroma, model cache links and PDFs under ``--storage`` (never Cloudinary);
  * keeps the configured Studio provider (Ollama) and never enables paid providers.

Usage (from backend/):
  .venv/bin/python scripts/run_isolated_studio.py --port 8010 \
      --mongo mongodb://127.0.0.1:27129 --database citewise_e2e_demo --storage /tmp/citewise-e2e
"""
import argparse
import json
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def configure_isolation(mongo, database, storage, origins="http://localhost:5180,http://127.0.0.1:5180"):
    """Point CiteWise at a loopback ``citewise_e2e_*`` database and local storage. Never Cloudinary or paid APIs."""
    if not database.startswith("citewise_e2e_"):
        sys.exit("The isolated database name must start with citewise_e2e_.")
    if not re.fullmatch(r"mongodb://(?:127\.0\.0\.1|localhost):[0-9]+", mongo):
        sys.exit("Specify a single loopback MongoDB host and port.")
    storage = Path(storage).resolve()
    storage.mkdir(parents=True, exist_ok=True)
    models = storage / "models"
    if not models.exists() and (ROOT / "storage" / "models").exists():
        models.symlink_to(ROOT / "storage" / "models", target_is_directory=True)
    os.environ.update({
        "MONGODB_URI": mongo, "MONGODB_DATABASE": database, "STORAGE_DIRECTORY": str(storage),
        "ALLOWED_ORIGINS": origins, "SESSION_COOKIE_SECURE": "false",
        # A stable per-database secret keeps sessions and full-text grants valid across restarts
        # of the same isolated environment (resume tests); it is never used outside it.
        "JWT_SECRET": os.environ.get("CITEWISE_E2E_JWT_SECRET") or _isolated_secret(storage, database),
        "GOOGLE_CLIENT_ID": "isolated-local",
        # Placeholders satisfy configuration validation; storage is patched to local below.
        "CLOUDINARY_CLOUD_NAME": "isolated-local", "CLOUDINARY_API_KEY": "isolated-local",
        "CLOUDINARY_API_SECRET": "isolated-local",
        "CITEWISE_DEMO_MODE": "false", "STUDIO_OLLAMA_ENABLED": "true",
        "STUDIO_GROQ_ENABLED": "false", "STUDIO_GEMINI_ENABLED": "false",
        "OPENROUTER_API_KEY": "", "TAVILY_API_KEY": "",
    })
    sys.path.insert(0, str(ROOT))
    from app.services import ingestion
    from app.services.pdf_storage import LocalPdfStorage

    class IsolatedStorage(LocalPdfStorage):
        provider = "cloudinary"

        @staticmethod
        def public_id(paper_id):
            return f"isolated/{paper_id}"

        def view_url(self, paper_id):
            raise RuntimeError("isolated storage has no remote viewer")

    # Route every "cloudinary" read/write to the isolated local directory.
    ingestion.IngestionService.cloudinary_storage = property(
        lambda self: IsolatedStorage(self.settings.data_directory / "uploads"))
    return storage


def _isolated_secret(storage, database):
    path = storage / f".{database}.session-secret"
    if not path.exists():
        path.write_text(secrets.token_urlsafe(48))
        path.chmod(0o600)
    return path.read_text().strip()


class FixtureExternalSearch:
    """Replays saved, reviewed publication excerpts in place of the web search provider. Test use only: nothing is sent
    over the network, and results pass the same relevance filter as live search results."""

    def __init__(self, records):
        self.records = records

    def available(self):
        return True

    def cached(self, query):
        return None

    def search_with_trace(self, query):
        from app.providers.answers import ExternalEvidence
        from app.providers.external_search import SearchOutcome, TavilyExternalSearch
        # A live result page shows its byline; the saved excerpt does not, so the saved author list takes part in the
        # relevance check (never in the quoted content).
        relevant = [row for row in self.records if TavilyExternalSearch._relevant(
            query, f'{row["title"]} {row.get("author") or ""}', row["content"])]
        results = [ExternalEvidence(id=f"ext{index}", **row) for index, row in enumerate(relevant[:5], 1)]
        print(f"external fixture search results={len(results)} of {len(self.records)} (no network request)", flush=True)
        return SearchOutcome(results, False, len(self.records) - len(relevant), len(self.records))

    def search(self, query):
        return self.search_with_trace(query).results


def install_external_fixture(main_module, path):
    records = json.loads(path.read_text())
    main_module.TavilyExternalSearch = lambda *args, **kwargs: FixtureExternalSearch(records)
    print(f"external search replaced by {len(records)} saved excerpts from {path.name}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27129")
    parser.add_argument("--database", required=True)
    parser.add_argument("--storage", required=True)
    parser.add_argument("--origins", default="http://localhost:5180,http://127.0.0.1:5180")
    parser.add_argument("--external-fixture", help="JSON list of saved publication excerpts served instead of web search")
    args = parser.parse_args()
    configure_isolation(args.mongo, args.database, args.storage, args.origins)

    import uvicorn
    import app.main as main_module
    if args.external_fixture:
        install_external_fixture(main_module, Path(args.external_fixture))
    from app.main import app
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")


if __name__ == "__main__":
    main()
