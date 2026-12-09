#!/usr/bin/env bash
# End-to-end staging check of originality report downloads on the disposable AMD64 CI VM.
#
# A browser signs in to the real CiteWise API, which runs as its own unprivileged service account and reaches the
# PDF compiler only through the restricted worker socket started by check-rootless-ci.sh. The API indexes one public,
# openly licensed research PDF, checks a manuscript in the browser and serves Markdown and PDF reports. No model is
# called and nothing outside this VM is changed.
#
# Usage (from backend/, while the restricted worker is running):
#   bash ../deploy/staging/check-originality-staging.sh <stage-dir> <image> <rootless-runtime-dir> <compiler-user>
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "$(uname -m)" = x86_64
stage=$1 image=$2 runtime=$3 compiler=$4
app_user=citewise-app
root=/opt/citewise-staging
out="$RUNNER_TEMP/originality-staging"
api=http://127.0.0.1:8010
site=http://127.0.0.1:5180
socket=/run/citewise-latex.sock
python=$(command -v python)
mkdir -p "$out" "$RUNNER_TEMP/public-pdf"

# The application account owns only its own storage. Like production, it reaches the compiler through the
# worker socket's group and has no access to any Docker socket.
sudo useradd --system --no-create-home --shell /usr/sbin/nologin --gid nogroup "$app_user"
sudo install -d -m 0755 "$root" "$root/backend"
sudo install -d -m 0700 -o "$app_user" -g nogroup "$root/storage"
sudo cp -R app scripts .env "$root/backend/"
sudo -u "$app_user" "$python" - "$runtime" "$socket" <<'PY'
import socket
import sys

for endpoint in ("/var/run/docker.sock", f"{sys.argv[1]}/docker.sock"):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        try:
            connection.connect(endpoint)
        except (PermissionError, FileNotFoundError):
            continue
        raise SystemExit(f"The application account can access {endpoint}")
print("The application account cannot reach any Docker socket")
PY

# Installing the rootless Docker packages restarts the system Docker daemon, which stops the isolated database
# container (the registry is restarted the same way). Start it again and wait until it answers.
docker start citewise-ci-mongo >/dev/null
for attempt in {1..60}; do
    docker exec citewise-ci-mongo mongosh --quiet --eval 'db.runCommand({ping: 1}).ok' 2>/dev/null | grep -qx 1 && break
    sleep 1
done
# The database must be reachable by the application account.
if ! sudo -u "$app_user" "$python" -c 'import socket; socket.create_connection(("127.0.0.1", 27017), timeout=5).close()'; then
    docker ps -a --filter name=citewise-ci-mongo
    docker logs --tail 40 citewise-ci-mongo || true
    echo "The isolated MongoDB is not reachable from the application account"
    exit 1
fi

stop_services() {
    local status=$?
    if test "$status" -ne 0; then
        # Structured events name the failing startup step; traceback frames are omitted.
        sudo journalctl -u citewise-staging-api.service --no-pager -o cat |
            grep -E '"level":"ERROR"|lifespan_failure|"outcome":"failed"|Error|error' | grep -v '^ ' | tail -n 30 || true
        test -f "$out/preview.log" && tail -n 20 "$out/preview.log" || true
    fi
    sudo systemctl stop citewise-staging-api.service 2>/dev/null || true
    if test -n "${preview:-}"; then kill "$preview" 2>/dev/null || true; fi
    return "$status"
}
trap stop_services EXIT
sudo systemd-run --quiet --unit=citewise-staging-api --uid="$app_user" --gid=nogroup \
    -p MemoryAccounting=yes -p WorkingDirectory="$root/backend" \
    --setenv=HOME="$root/storage" --setenv=PYTHONDONTWRITEBYTECODE=1 \
    --setenv=ORCHESTRA_LATEX_SOCKET="$socket" --setenv=ORCHESTRA_LATEX_IMAGE="$image" \
    "$python" scripts/run_isolated_studio.py --port 8010 --mongo mongodb://127.0.0.1:27017 \
    --database citewise_e2e_staging --storage "$root/storage" --origins "$site,http://localhost:5180"
for attempt in {1..180}; do
    curl --fail --silent "$api/health" >/dev/null && break
    systemctl is-active --quiet citewise-staging-api.service || { echo "The staging API stopped during startup"; exit 1; }
    sleep 1
done
curl --fail --silent --show-error "$api/health" >/dev/null
(cd ../frontend && CITEWISE_API_PROXY="$api" npx vite preview --port 5180 --strictPort --host 127.0.0.1 >"$out/preview.log" 2>&1) &
preview=$!
for attempt in {1..30}; do
    curl --fail --silent "$site/login" >/dev/null && break
    sleep 1
done

# Public research source: Experiment 1 of the audiovisual Stroop study (PLOS ONE, CC BY 4.0), pinned by hash in the seed.
curl --fail --silent --show-error --location --max-time 120 -o "$RUNNER_TEMP/public-pdf/paper.pdf" \
    "https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.0210736&type=printable"
python ../deploy/staging/seed-originality-staging.py "$api" "$RUNNER_TEMP/public-pdf/paper.pdf" "$out/state.json"

(cd ../frontend && node scripts/staging-originality-downloads.mjs "$site" "$out/state.json" "$out" --pdf)
python ../deploy/staging/verify-originality-downloads.py "$out"

# Queue limit and timeout recovery through the application: hold the single compiler slot with a document that
# never finishes, then request four reports at once. One runs and two wait in the application queue, the fourth is
# refused with 429; when the worker stops the stuck document at its time limit, the waiting reports are produced.
sudo -u "$app_user" env PYTHONPATH="$root/backend" PYTHONDONTWRITEBYTECODE=1 "$python" - "$image" "$socket" \
    >"$out/hold.log" 2>&1 <<'PY' &
import sys
from time import monotonic
from app.services.orchestra_compiler import compile_pdf
from app.services.writing_errors import WritingProviderError

start = monotonic()
looping = b"\\documentclass{article}\\begin{document}\\def\\spin{\\spin}\\spin\\end{document}\n"
try:
    compile_pdf({"manuscript.tex": looping}, sys.argv[1], service_socket=sys.argv[2])
except WritingProviderError as error:
    print(f"held_slot_outcome={error.category} seconds={monotonic() - start:.1f}")
    raise SystemExit(0 if error.category == "latex_timeout" else 1)
raise SystemExit("A non-terminating document produced a PDF")
PY
hold=$!
sleep 3
(cd ../frontend && node scripts/staging-originality-downloads.mjs "$site" "$out/state.json" "$out" --queue)
wait "$hold"
cat "$out/hold.log"

test -z "$(sudo -H -u "$compiler" env XDG_RUNTIME_DIR="$runtime" docker --host "unix://$runtime/docker.sock" ps -aq --filter name=citewise-latex-)"
sudo test -z "$(sudo find /var/lib/citewise-latex -mindepth 1 -maxdepth 1 -name 'citewise-latex-*' -print -quit)"
echo "No compiler containers or scratch directories remain"

peak=$(systemctl show citewise-staging-api.service -p MemoryPeak --value)
printf 'API service memory peak %s MiB; compiler worker peak %s MiB; rootless runtime peak %s MiB\n' \
    "$((peak / 1048576))" \
    "$(( $(systemctl show citewise-latex.service -p MemoryPeak --value) / 1048576 ))" \
    "$(( $(systemctl show "user@$(id -u "$compiler").service" -p MemoryPeak --value) / 1048576 ))"
# The API including the local embedding model must leave room for the compiler on a 2 GB host.
test "$peak" -lt $((1024 * 1048576))
free -m
echo "Originality staging check passed"
