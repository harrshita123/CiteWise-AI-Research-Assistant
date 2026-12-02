#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
python_bin=${AUDIT_PYTHON:-python3}
mongo_bin=${AUDIT_MONGOD:-mongod}
port=${CITEWISE_HOSTED_TEST_MONGO_PORT:-29754}
case "$port" in ''|*[!0-9]*) exit 2;; esac

fixture_dir=$(mktemp -d "${TMPDIR:-/tmp}/citewise-hosted-audit.XXXXXXXX")
mongo_pid=
cleanup() {
  status=$?
  if [ -n "$mongo_pid" ]; then
    kill -TERM "$mongo_pid" 2>/dev/null || true
    wait "$mongo_pid" || true
  fi
  if [ "$status" -ne 0 ] && [ -f "$fixture_dir/mongo.log" ]; then
    tail -n 12 "$fixture_dir/mongo.log" >&2
  fi
  rm -rf "$fixture_dir"
}
trap cleanup EXIT
trap 'exit 130' HUP INT TERM

"$mongo_bin" --dbpath "$fixture_dir" --bind_ip 127.0.0.1 --port "$port" --replSet phase4fixture   --logpath "$fixture_dir/mongo.log" &
mongo_pid=$!
export CITEWISE_HOSTED_TEST_MONGO_PORT="$port"
"$python_bin" - "$port" "$mongo_pid" "$fixture_dir" <<'PY'
import os
import sys
from time import monotonic, sleep

from pymongo import MongoClient
from pymongo.errors import PyMongoError

port, pid = map(int, sys.argv[1:3])
fixture_dir = sys.argv[3]
with MongoClient("127.0.0.1", port, directConnection=True, timeoutMS=500) as client:
    deadline = monotonic() + 25
    initiated = False
    while monotonic() < deadline:
        os.kill(pid, 0)
        try:
            hello = client.admin.command("hello")
            # Match the spawned server before running any fixture commands.
            if client.admin.command("serverStatus")["pid"] != pid:
                raise SystemExit("The configured fixture port belongs to another process.")
            opts = client.admin.command("getCmdLineOpts")["parsed"]
            if os.path.realpath(opts["storage"]["dbPath"]) != os.path.realpath(fixture_dir):
                raise SystemExit("Unexpected fixture database directory.")
            if hello.get("setName") == "phase4fixture" and hello.get("isWritablePrimary"):
                break
            if not initiated:
                client.admin.command("replSetInitiate", {"_id": "phase4fixture",
                    "members": [{"_id": 0, "host": f"127.0.0.1:{port}"}]})
                initiated = True
        except PyMongoError:
            pass
        sleep(0.1)
    else:
        raise SystemExit("Disposable MongoDB replica set did not become primary.")
PY

cd backend
export PYTHONPATH=.:tests:../audit TOKENIZERS_PARALLELISM=false OMP_NUM_THREADS=1
export MONGODB_URI=mongodb://127.0.0.1:"$port" MONGODB_DATABASE=citewise_phase4_check
export JWT_SECRET=phase4-synthetic-signing-key-00000000000 GOOGLE_CLIENT_ID=fixture
export CLOUDINARY_CLOUD_NAME=fixture CLOUDINARY_API_KEY=fixture CLOUDINARY_API_SECRET=fixture
export CITEWISE_DEMO_MODE=false OPENROUTER_API_KEY='' TAVILY_API_KEY=''
export CITEWISE_HOSTED_DEEPSEEK_ENABLED=false DEEPSEEK_API_KEY=''
export STUDIO_OLLAMA_ENABLED=false STUDIO_GROQ_ENABLED=false STUDIO_GEMINI_ENABLED=false
test ! -f .env
"$python_bin" -m unittest -v test_hosted_deepseek
if ! "$python_bin" -m unittest -q test_openrouter_answers test_claim_verification test_final_verification \
    >"$fixture_dir/regression.log" 2>&1; then
  tail -n 100 "$fixture_dir/regression.log" >&2
  exit 1
fi
tail -n 5 "$fixture_dir/regression.log"
