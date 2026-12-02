"""Build with fake server-side credentials and assert they cannot reach the web assets."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_ONLY = ("JWT_SECRET", "MONGODB_URI", "CLOUDINARY_API_SECRET", "OPENROUTER_API_KEY", "TAVILY_API_KEY",
               "STUDIO_GEMINI_API_KEY", "STUDIO_GROQ_API_KEY", "DEEPSEEK_API_KEY")


def main():
    frontend = ROOT / "frontend"
    if any(path.name != ".env.example" for path in frontend.glob(".env*")):
        raise RuntimeError("Run from a clean audit worktree without frontend environment files.")
    dest = ROOT / "audit/artifacts/phase3-frontend-canary"
    canaries = {key: f"canary-server-boundary-{index}-2026" for index, key in enumerate(SERVER_ONLY)}
    public = "canary-audit-public-client.apps.googleusercontent.com"
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TMPDIR", "SYSTEMROOT") if key in os.environ}
    env.update(canaries, VITE_GOOGLE_CLIENT_ID=public, VITE_API_BASE_URL="", VITE_FRONTEND_ONLY="false")
    subprocess.run(["npm", "run", "build", "--", "--outDir", str(dest), "--emptyOutDir"],
                   cwd=frontend, env=env, check=True)
    files = [path for path in dest.rglob("*") if path.is_file()]
    data = b"\n".join(path.read_bytes() for path in files)
    assert public.encode() in data, "Public OAuth client canary did not reach the connected build"
    leaked = [key for key, value in canaries.items() if value.encode() in data]
    if leaked:
        sys.exit("Server-only canaries found in build: " + ", ".join(leaked))
    print(f"PASS {len(SERVER_ONLY)} server-only canaries excluded from {len(files)} files; public OAuth ID present")


if __name__ == "__main__":
    main()
