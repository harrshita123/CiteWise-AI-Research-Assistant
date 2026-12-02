"""Run two isolated API processes in sequence against the same disposable fixture data."""
import argparse
import os
import re
import secrets
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import httpx
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def run_backend(port, env, log_path):
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port),
             "--workers", "1", "--no-access-log"],
            cwd=ROOT / "backend", env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def wait_ready(process, client):
    started = monotonic()
    while monotonic() - started < 20:
        if process.poll() is not None:
            raise RuntimeError("Isolated backend exited before readiness")
        try:
            if client.get("/ready").status_code == 200:
                assert client.get("/health").json() == {"status": "ok"}
                return monotonic() - started
        except httpx.TransportError:
            pass
        sleep(.15)
    raise RuntimeError("Isolated backend readiness timed out")


def rss_mib(pid):
    result = subprocess.check_output(["ps", "-o", "rss=", "-p", str(pid)], text=True)
    return round(int(result.strip()) / 1024, 1)


def check(mongo_uri, artifacts):
    database = "citewise_startup_audit_" + uuid4().hex
    with TemporaryDirectory(prefix="citewise-startup-audit-") as directory, MongoClient(
            mongo_uri, serverSelectionTimeoutMS=2400) as mongo:
        # Limit the subprocess environment to synthetic settings and basic runtime paths.
        env = {key: os.environ[key] for key in ("PATH", "LANG", "TMPDIR", "SYSTEMROOT") if key in os.environ}
        env.update({
            "HOME": directory, "MONGODB_URI": mongo_uri, "MONGODB_DATABASE": database,
            "STORAGE_DIRECTORY": directory, "JWT_SECRET": secrets.token_urlsafe(48),
            "GOOGLE_CLIENT_ID": "fixture", "CITEWISE_DEMO_MODE": "false",
            "CLOUDINARY_CLOUD_NAME": "fixture", "CLOUDINARY_API_KEY": "fixture",
            "CLOUDINARY_API_SECRET": "fixture", "OPENROUTER_API_KEY": "", "TAVILY_API_KEY": "",
            "STUDIO_OLLAMA_ENABLED": "false", "STUDIO_GROQ_ENABLED": "false", "STUDIO_GEMINI_ENABLED": "false",
            "SESSION_COOKIE_SECURE": "false", "LOG_FORMAT": "json", "TOKENIZERS_PARALLELISM": "false",
            "OMP_NUM_THREADS": "1",
        })
        if (ROOT / "backend/.env").exists():
            raise RuntimeError("Run from a clean audit worktree without a backend .env")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        artifacts.mkdir(parents=True, exist_ok=True)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=3, trust_env=False) as client:
                for cycle in ("initial", "restart"):
                    with run_backend(port, env, artifacts / f"phase3-backend-{cycle}.log") as process:
                        ready_in = wait_ready(process, client)
                        print(f"{cycle}: ready in {ready_in:.2f}s, API process RSS at readiness {rss_mib(process.pid)} MiB")
                        if cycle == "initial":
                            signup = client.post("/api/v1/auth/signup", json={
                                "name": "Restart Fixture", "email": "restart-fixture@example.com",
                                "password": "local-only-fixture-password",
                            })
                            assert signup.status_code == 201
                            assert mongo[database].auth_rate_buckets.index_information()["expires_at_1"]["expireAfterSeconds"] == 0
                        assert client.get("/api/v1/auth/me").status_code == 200
                        assert client.get("/api/v1/papers/summary").json() == {"total": 0, "ready": 0, "processing": 0, "failed": 0}
                print("PASS real API restart preserves fixture authentication and data, with provider inference off")
        finally:
            mongo.drop_database(database)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mongo", default="mongodb://127.0.0.1:27017")
    parser.add_argument("--artifacts", type=Path, default=ROOT / "audit/artifacts")
    args = parser.parse_args()
    if not re.fullmatch(r"mongodb://127\.0\.0\.1:\d+", args.mongo):
        parser.error("Use a loopback Mongo database.")
    check(args.mongo, args.artifacts)
