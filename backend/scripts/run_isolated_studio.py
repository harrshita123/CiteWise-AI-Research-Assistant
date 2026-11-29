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
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8010)
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27129")
    parser.add_argument("--database", required=True)
    parser.add_argument("--storage", required=True)
    parser.add_argument("--origins", default="http://localhost:5180,http://127.0.0.1:5180")
    args = parser.parse_args()
    if not args.database.startswith("citewise_e2e_"):
        sys.exit("The isolated database name must start with citewise_e2e_.")
    if not args.mongo.startswith(("mongodb://127.0.0.1", "mongodb://localhost")):
        sys.exit("Only a loopback MongoDB instance is allowed.")
    storage = Path(args.storage).resolve()
    storage.mkdir(parents=True, exist_ok=True)
    models = storage / "models"
    if not models.exists() and (ROOT / "storage" / "models").exists():
        models.symlink_to(ROOT / "storage" / "models", target_is_directory=True)
    os.environ.update({
        "MONGODB_URI": args.mongo, "MONGODB_DATABASE": args.database, "STORAGE_DIRECTORY": str(storage),
        "ALLOWED_ORIGINS": args.origins, "SESSION_COOKIE_SECURE": "false",
        # Placeholders satisfy configuration validation; storage is patched to local below.
        "CLOUDINARY_CLOUD_NAME": "isolated-local", "CLOUDINARY_API_KEY": "isolated-local",
        "CLOUDINARY_API_SECRET": "isolated-local",
        "STUDIO_GROQ_ENABLED": "false", "STUDIO_GEMINI_ENABLED": "false",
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

    import uvicorn
    from app.main import app
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
