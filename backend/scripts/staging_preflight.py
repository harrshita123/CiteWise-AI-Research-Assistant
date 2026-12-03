"""Read-only staging preflight for the 2 GB VPS deployment. No AI call, no database write, no secret printed.

  .venv/bin/python scripts/staging_preflight.py [--env-file /etc/citewise/backend.env] [--check-cloudinary]

Exit status 1 when any check fails. Index checks report what the application will create at startup; run the
preflight again after the first start to confirm the indexes exist.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from dotenv import dotenv_values

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

EXPECTED_TTL = {("auth_sessions", "expires_at"), ("auth_rate_buckets", "expires_at"), ("research_answer_cache", "expires"),
                ("hosted_usage_counters", "expires")}
EXPECTED_HOSTED = [("hosted_usage_attempts", [("account", 1), ("state", 1), ("expires", 1)]),
                   ("hosted_usage_attempts", [("account", 1), ("operation_key", 1)]),
                   ("hosted_usage_attempts", [("account", 1), ("user", 1), ("created", -1)])]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=str(Path(__file__).resolve().parents[1] / ".env"))
    parser.add_argument("--check-cloudinary", action="store_true", help="authenticated read-only Cloudinary ping")
    args = parser.parse_args()
    env = {**{k: v for k, v in dotenv_values(args.env_file).items() if v is not None}, **os.environ}
    results = []

    def check(name, ok, detail="", warn=False):
        results.append({"check": name, "status": "pass" if ok else ("warn" if warn else "fail"), "detail": detail})

    for name in ("MONGODB_URI", "MONGODB_DATABASE", "JWT_SECRET", "ALLOWED_ORIGINS", "GOOGLE_CLIENT_ID",
                 "CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET"):
        check(f"setting {name}", bool(env.get(name)), "present" if env.get(name) else "missing")
    check("JWT_SECRET length >= 32", len(env.get("JWT_SECRET", "")) >= 32)
    origins = [item.strip() for item in env.get("ALLOWED_ORIGINS", "").split(",") if item.strip()]
    check("ALLOWED_ORIGINS are https", bool(origins) and all(item.startswith("https://") and not item.endswith("/") for item in origins))
    check("SESSION_COOKIE_SECURE=true", env.get("SESSION_COOKIE_SECURE", "").lower() == "true")
    check("SESSION_DURATION_MINUTES (idle timeout)", True, env.get("SESSION_DURATION_MINUTES", "60 (default)"))
    check("SESSION_MAX_HOURS (absolute limit)", True, env.get("SESSION_MAX_HOURS", "12 (default)"))
    check("CITEWISE_DEMO_MODE off", env.get("CITEWISE_DEMO_MODE", "false").lower() != "true")
    # The 8B local model cannot run on the 2 GB VPS: inference must be hosted.
    check("Studio local model disabled", env.get("STUDIO_OLLAMA_ENABLED", "false").lower() != "true")
    check("Research Q&A not on local Ollama", env.get("RESEARCH_QA_PROVIDER", "openrouter") != "ollama")
    max_pdf = int(env.get("MAX_PDF_SIZE_MB", "25"))
    request_max = int(env.get("CITEWISE_UPLOAD_REQUEST_MAX", "27262976"))
    check("Caddy upload limit = (MAX_PDF_SIZE_MB + 1) MiB", request_max == (max_pdf + 1) * 1_048_576,
          f"MAX_PDF_SIZE_MB={max_pdf}, CITEWISE_UPLOAD_REQUEST_MAX={request_max}")

    hosted = None
    try:
        from app.providers.hosted_routes import HostedConfiguration
        hosted = HostedConfiguration.from_environment(env)
        check("hosted DeepSeek configuration", True,
              "disabled" if hosted is None else f"enabled: roles {sorted(hosted.routes)}; models {sorted({r.model for r in hosted.routes.values()})}")
    except ValueError as exc:
        check("hosted DeepSeek configuration", False, str(exc))

    try:
        from pymongo import MongoClient
        from pymongo.read_concern import ReadConcern
        from pymongo.write_concern import WriteConcern
        client = MongoClient(env["MONGODB_URI"], serverSelectionTimeoutMS=8000)
        database = client[env["MONGODB_DATABASE"]]
        client.admin.command("ping")
        check("MongoDB reachable", True)
        try:
            with client.start_session() as session:
                session.with_transaction(lambda s: database["hosted_usage_counters"].find_one({}, session=s),
                                         read_concern=ReadConcern("snapshot"), write_concern=WriteConcern("majority"))
            check("MongoDB transactions (majority)", True)
        except Exception as exc:
            check("MongoDB transactions (majority)", False, f"{type(exc).__name__}: needs a replica set or Atlas",
                  warn=hosted is None)
        status = client.admin.command("connectionStatus", showPrivileges=True)
        actions = {action for privilege in status["authInfo"].get("authenticatedUserPrivileges", [])
                   for action in privilege.get("actions", [])}
        check("role can create indexes", not status["authInfo"].get("authenticatedUsers") or "createIndex" in actions,
              "no authentication (local)" if not status["authInfo"].get("authenticatedUsers") else "")
        names = set(database.list_collection_names())
        for collection, field in sorted(EXPECTED_TTL):
            if collection.startswith("hosted_") and hosted is None:
                continue
            info = database[collection].index_information() if collection in names else {}
            ttl = any(row.get("key") == [(field, 1)] and row.get("expireAfterSeconds") == 0 for row in info.values())
            check(f"TTL index {collection}.{field}", ttl, "" if ttl else "created by the application at startup or first use", warn=not ttl)
        for collection, key in EXPECTED_HOSTED if hosted is not None else []:
            info = database[collection].index_information() if collection in names else {}
            present = any(row.get("key") == key for row in info.values())
            check(f"index {collection} {key}", present, "" if present else "created by the application at startup", warn=not present)
    except Exception as exc:
        check("MongoDB checks", False, type(exc).__name__)

    if args.check_cloudinary:
        import requests
        cloud = env.get("CLOUDINARY_CLOUD_NAME", "")
        reply = requests.get(f"https://api.cloudinary.com/v1_1/{cloud}/ping",
                             auth=(env.get("CLOUDINARY_API_KEY", ""), env.get("CLOUDINARY_API_SECRET", "")), timeout=15)
        check("Cloudinary authenticated ping", reply.status_code == 200, f"HTTP {reply.status_code}")

    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        values = {line.split(":")[0]: int(line.split()[1]) for line in meminfo.read_text().splitlines() if line.split()[1:]}
        total, swap = values.get("MemTotal", 0) // 1024, values.get("SwapTotal", 0) // 1024
        check("memory", total >= 1800, f"{total} MiB RAM, {swap} MiB swap")
        check("swap configured", swap >= 1024, f"{swap} MiB", warn=True)
    print(json.dumps(results, indent=1))
    return 1 if any(row["status"] == "fail" for row in results) else 0


if __name__ == "__main__":
    sys.exit(main())
