#!/usr/bin/env bash
set -euo pipefail

# Run only on the disposable, GitHub-hosted Studio CI VM.
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "$(uname -m)" = x86_64
image=$1
[[ "$image" =~ ^localhost:5000/citewise-latex@sha256:[0-9a-f]{64}$ ]]
stage=/run/citewise-latex-ci
compiler=citewise-latex-ci


if ! command -v dockerd-rootless-setuptool.sh >/dev/null || ! command -v newuidmap >/dev/null ||
    ! command -v slirp4netns >/dev/null; then
    sudo install -d -m 0755 /etc/apt/keyrings
    curl -fsSL --max-time 20 https://download.docker.com/linux/ubuntu/gpg |
        sudo tee /etc/apt/keyrings/citewise-docker.asc >/dev/null
    printf '%s\n' 'deb [arch=amd64 signed-by=/etc/apt/keyrings/citewise-docker.asc] https://download.docker.com/linux/ubuntu noble stable' |
        sudo tee /etc/apt/sources.list.d/citewise-docker.list >/dev/null
    sudo apt-get update -qq
    sudo apt-get install -y --no-install-recommends docker-ce-rootless-extras uidmap dbus-user-session slirp4netns
fi
if ! command -v socat >/dev/null; then
    sudo apt-get install -y --no-install-recommends socat
fi
sudo useradd --create-home --user-group --shell /bin/bash "$compiler"
uid=$(id -u "$compiler")
runtime="/run/user/$uid"
as_compiler() {
    sudo -H -u "$compiler" env XDG_RUNTIME_DIR="$runtime" DBUS_SESSION_BUS_ADDRESS="unix:path=$runtime/bus" \
        XDG_CONFIG_HOME="/home/$compiler/.config" XDG_DATA_HOME="/home/$compiler/.local/share" \
        DOCKER_CONFIG="/home/$compiler/.docker" "$@"
}
sudo mkdir -p /etc/systemd/system/user@.service.d
printf '[Service]\nDelegate=cpu cpuset io memory pids\n' | sudo tee /etc/systemd/system/user@.service.d/citewise-ci.conf >/dev/null
sudo systemctl daemon-reload
sudo loginctl enable-linger "$compiler"
trap 'sudo journalctl -u "user@$uid.service" -n 20 --no-pager' ERR
sudo systemctl start "user@$uid.service"
as_compiler systemctl --user show-environment >/dev/null
as_compiler mkdir -p "/home/$compiler/.config/systemd/user/docker.service.d" "/home/$compiler/.config/docker"
# The temporary bridge exposes only the CI registry inside the daemon namespace.
# Compile containers still use --network=none through the production worker.
printf '[Service]\nEnvironment=DOCKERD_ROOTLESS_ROOTLESSKIT_NET=slirp4netns DOCKERD_ROOTLESS_ROOTLESSKIT_DISABLE_HOST_LOOPBACK=true XDG_RUNTIME_DIR=%s DBUS_SESSION_BUS_ADDRESS=unix:path=%s/bus XDG_CONFIG_HOME=/home/%s/.config XDG_DATA_HOME=/home/%s/.local/share\n' \
    "$runtime" "$runtime" "$compiler" "$compiler" |
    as_compiler tee "/home/$compiler/.config/systemd/user/docker.service.d/registry.conf" >/dev/null
# This daemon only pulls from the local registry and runs containers with no network.
printf '{"bridge":"none","iptables":false,"ip6tables":false,"exec-opts":["native.cgroupdriver=systemd"]}\n' |
    as_compiler tee "/home/$compiler/.config/docker/daemon.json" >/dev/null
if ! as_compiler dockerd-rootless-setuptool.sh install --force; then
    sudo journalctl "_UID=$uid" _SYSTEMD_USER_UNIT=docker.service -n 25 --no-pager
    exit 1
fi
as_compiler systemctl --user is-active docker.service
measure() { sudo python3 ../deploy/latex/ci-measure-resources.py "$@"; }
measure snapshot daemon_started "$uid"
as_compiler docker --host "unix://$runtime/docker.sock" info \
    --format '{{json .SecurityOptions}}|{{.CgroupVersion}}|{{.CgroupDriver}}|{{.MemoryLimit}}|{{.SwapLimit}}|{{.CPUCfsQuota}}|{{.PidsLimit}}'
sudo cat "/sys/fs/cgroup/user.slice/user-$uid.slice/user@$uid.service/cgroup.controllers"
docker start citewise-ci-registry >/dev/null
curl --fail --silent --show-error --retry 5 --retry-all-errors --max-time 3 http://127.0.0.1:5000/v2/ >/dev/null
# The daemon can report active before rootlesskit has written its child PID; wait for it.
child=
for attempt in {1..30}; do
    child=$(as_compiler cat "$runtime/dockerd-rootless/child_pid" 2>/dev/null || true)
    [[ "$child" =~ ^[1-9][0-9]*$ ]] && break
    sleep 1
done
[[ "$child" =~ ^[1-9][0-9]*$ ]] || { echo "The rootless daemon did not record its child process" >&2; exit 1; }
test "$(sudo readlink "/proc/$child/ns/net")" != "$(readlink /proc/self/ns/net)"
bridge=$(sudo mktemp -d /run/citewise-registry.XXXXXX)

stop_bridge() {
    sudo systemctl stop citewise-registry-guest.service citewise-registry-host.service
    sudo rm -f "$bridge/registry.sock" "$bridge/manifest.json"
    sudo rmdir "$bridge"
}
trap stop_bridge EXIT
sudo systemd-run --quiet --unit=citewise-registry-host socat \
    "UNIX-LISTEN:$bridge/registry.sock,fork,mode=0600" TCP:127.0.0.1:5000
sudo systemd-run --quiet --unit=citewise-registry-guest nsenter --target "$child" --net socat \
    TCP4-LISTEN:5000,bind=127.0.0.1,reuseaddr,fork "UNIX-CONNECT:$bridge/registry.sock"
digest=${image##*@}
# Hash only a completed response. Streaming curl retries can duplicate a partial body.
manifest="$bridge/manifest.json"
sudo nsenter --target "$child" --net curl --fail --silent --show-error --retry 5 --retry-all-errors \
    --max-time 5 -o "$manifest" \
    -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
    "http://127.0.0.1:5000/v2/citewise-latex/manifests/$digest"
actual=$(sudo sha256sum "$manifest" | awk '{print "sha256:" $1}')
if [[ "$actual" != "$digest" ]]; then
    printf 'Pinned manifest digest mismatch: expected %s, received %s\n' "$digest" "$actual" >&2
    exit 1
fi
time as_compiler timeout 90s docker --host "unix://$runtime/docker.sock" pull "$image"
as_compiler docker --host "unix://$runtime/docker.sock" image inspect "$image" --format '{{.Os}}/{{.Architecture}}' |
    grep -Fx linux/amd64
measure snapshot image_pulled "$uid"
stop_bridge
trap - EXIT

mkdir -p "$RUNNER_TEMP/citewise-latex-fixtures"
export FIXTURES="$RUNNER_TEMP/citewise-latex-fixtures"
python - <<'PY'
import os
from pathlib import Path
from benchmarks.latex.measure_compile import PROJECT
from app.services.originality_document import originality_document, originality_pdf_bundle
from app.services.publication_templates import manuscript_revision, render_latex

for template in ("ieee_conference", "springer_lncs"):
    directory = Path(os.environ["FIXTURES"]) / template
    for name, data in render_latex(PROJECT, {}, template, revision=manuscript_revision(PROJECT, 1))[0].items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
report_dir = Path(os.environ["FIXTURES"]) / "originality_report"
report_dir.mkdir()
long_text = "Calibrated sensors recorded 25% of the signal at 50 & 60 Hz. " * 9
matches = [{"section_title": "Methods", "category_label": "Exact overlap", "text": long_text,
            "review": "open", "source": {"title": "Measurement {reference} #1", "page": page,
                                         "excerpt": {"matched": long_text}}} for page in range(1, 31)]
document = originality_document({"matches": matches, "outdated": True}, {"title": "Calibration & café"})
for name, data in originality_pdf_bundle(document).items():
    (report_dir / name).write_bytes(data)

PY
sudo install -d -m 0755 "$stage/app/services"
sudo install -m 0644 app/__init__.py "$stage/app/"
sudo install -m 0644 app/services/{__init__,orchestra_compiler,latex_worker,writing_errors,compile_queue}.py "$stage/app/services/"
sudo cp -r "$FIXTURES" "$stage/fixtures"
sudo install -m 0644 ../deploy/latex/ci-compile-rounds.py "$stage/"
sudo install -d -m 0700 -o nobody -g nogroup "$stage/output"
sed "s/SocketGroup=citewise/SocketGroup=nogroup/" ../deploy/latex/citewise-latex.socket |
    sudo tee /run/systemd/system/citewise-latex.socket >/dev/null
sed -e "s/User=citewise-latex/User=$compiler/" -e "s/Group=citewise-latex/Group=$compiler/" \
    -e "s@WorkingDirectory=/opt/citewise/backend@WorkingDirectory=$stage@" \
    -e "s@EnvironmentFile=/etc/citewise/latex.env@EnvironmentFile=$stage/compiler.env@" ../deploy/latex/citewise-latex.service |
    sudo tee /run/systemd/system/citewise-latex.service >/dev/null
sudo install -d -m 0755 /run/systemd/system/citewise-latex.service.d
printf '[Service]\nBindPaths=%s/docker.sock\n' "$runtime" |
    sudo tee /run/systemd/system/citewise-latex.service.d/docker-socket.conf >/dev/null
sudo install -m 0600 /dev/null "$stage/compiler.env"
printf 'DOCKER_HOST=unix://%s/docker.sock\nORCHESTRA_LATEX_IMAGE=%s\n' "$runtime" "$image" |
    sudo tee "$stage/compiler.env" >/dev/null
sudo systemctl daemon-reload
trap 'sudo journalctl -u citewise-latex.service -n 20 --no-pager; sudo systemctl stop citewise-latex.socket citewise-latex.service' EXIT
sudo systemctl start citewise-latex.socket citewise-latex.service
# Run the report endpoint against this worker under the socket-only identity.
sudo cp -R app/. "$stage/app/"
sudo install -m 0644 tests/test_originality.py "$stage/"
sudo install -m 0644 .env "$stage/.env"
sudo -u nobody env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$stage" \
    CITEWISE_TEST_LATEX_SOCKET=/run/citewise-latex.sock ORCHESTRA_LATEX_SOCKET=/run/citewise-latex.sock \
    ORCHESTRA_LATEX_IMAGE="$image" "$(command -v python)" -m unittest \
    test_originality.ServiceAndEndpointTests.test_originality_attachment_through_rootless_socket
load_dir=$(mktemp -d "$RUNNER_TEMP/citewise-index-load.XXXXXX")
PYTHONPATH="$PWD" python ../deploy/latex/ci-index-load.py "$load_dir" &
load_pid=$!
stop_load() {
    touch "$load_dir/stop"
    wait "$load_pid"
}
trap 'stop_load; sudo journalctl -u citewise-latex.service -n 20 --no-pager; sudo systemctl stop citewise-latex.socket citewise-latex.service' EXIT
for delay in {1..20}; do
    if test -f "$load_dir/ready"; then break; fi
    kill -0 "$load_pid"
    sleep 1
done
test -f "$load_dir/ready"
sudo -u daemon /usr/bin/python3 - <<'PYDENIED'
import socket

with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
    try:
        connection.connect("/run/citewise-latex.sock")
    except PermissionError:
        pass
    else:
        raise SystemExit("Unrelated system account can access the compiler")
PYDENIED
sudo -u nobody env PYTHONPATH="$stage" /usr/bin/python3 - "$stage" "$image" "$runtime" <<'PY'
import socket
import sys
from contextlib import ExitStack
from pathlib import Path
from time import monotonic
from app.services.latex_worker import BUSY, READY, TRANSFER_SECONDS
from app.services.orchestra_compiler import compile_pdf

stage, image, runtime = sys.argv[1:]
for endpoint in ("/var/run/docker.sock", f"{runtime}/docker.sock"):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        try:
            conn.connect(endpoint)
        except PermissionError:
            continue
        raise SystemExit(f"Application identity can access {endpoint}")
with ExitStack() as sockets:
    clients = [sockets.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) for _ in range(4)]
    for client in clients:
        client.settimeout(TRANSFER_SECONDS + 3)
        client.connect("/run/citewise-latex.sock")
    assert clients[0].recv(1) == READY
    assert clients[3].recv(1) == BUSY
    start = monotonic()
    assert len(clients[0].recv(4)) == 4  # Stalled request receives the bounded-time error packet.
    for client in clients[1:3]:
        assert client.recv(1) == READY
        client.sendall(b"\0" * 4)
        while client.recv(4096):
            pass
    print(f"Queue overflow rejected, stalled request recovered in {monotonic() - start:.3f}s")
root = Path(stage)
for directory in (root / "fixtures").iterdir():
    start = monotonic()
    files = {str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
    try:
        pdf = compile_pdf(files, image, service_socket="/run/citewise-latex.sock")
    except Exception as error:
        print(f"{directory.name} failed: {error}\n{getattr(error, 'log', '')[-3000:]}")
        raise
    (root / "output" / f"{directory.name}.pdf").write_bytes(pdf)
    print(f"{directory.name} compiled through the restricted socket in {monotonic() - start:.3f}s")
from app.services.writing_errors import WritingProviderError
start = monotonic()
looping = b"\\documentclass{article}\\begin{document}\\def\\spin{\\spin}\\spin\\end{document}\n"
try:
    compile_pdf({"manuscript.tex": looping}, image, service_socket="/run/citewise-latex.sock")
except WritingProviderError as error:
    assert error.category == "latex_timeout", error.category
else:
    raise SystemExit("A non-terminating document produced a PDF")
print(f"Non-terminating document stopped with latex_timeout after {monotonic() - start:.3f}s")
start = monotonic()
directory = next((root / "fixtures").iterdir())
files = {str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
assert compile_pdf(files, image, service_socket="/run/citewise-latex.sock").startswith(b"%PDF-")
print(f"Worker recovered after the timeout: {directory.name} compiled in {monotonic() - start:.3f}s")
PY
stop_load
trap 'sudo journalctl -u citewise-latex.service -n 20 --no-pager; sudo systemctl stop citewise-latex.socket citewise-latex.service' EXIT
# Browser, application and restricted compiler together, as deployed.
bash ../deploy/staging/check-originality-staging.sh "$stage" "$image" "$runtime" "$compiler"
# The output folder belongs to the application identity (0700), so the glob is expanded by root.
sudo sh -c 'cp "$1"/output/*.pdf "$2"/' copy "$stage" "$FIXTURES"
test -z "$(as_compiler env DOCKER_HOST="unix://$runtime/docker.sock" docker ps -aq --filter name=citewise-latex-)"
echo "No compiler containers remain after the timeout"
python - <<'PY'
import os
from pathlib import Path
from app.services.publication_templates import PROFILES, pdf_checks

root = Path(os.environ["FIXTURES"])
for template in ("ieee_conference", "springer_lncs"):
    measured, issues = pdf_checks((root / f"{template}.pdf").read_bytes(), PROFILES[template])
    assert not issues, issues
    print(template, measured)
import pymupdf
with pymupdf.open(root / "originality_report.pdf") as pdf:
    text = " ".join(" ".join(page.get_text().split()) for page in pdf)
    assert len(pdf) > 1 and "Calibration & café" in text and "Measurement {reference} #1" in text
    assert "Before final export" in text and "manuscript changed after this check" in text
    print(f"Originality report compiled through the restricted socket into {len(pdf)} pages")

PY
sudo test -z "$(sudo find /var/lib/citewise-latex -mindepth 1 -maxdepth 1 -name 'citewise-latex-*' -print -quit)"
sudo systemctl show citewise-latex.service "user@$uid.service" -p MemoryCurrent -p MemoryPeak -p CPUUsageNSec
free -m

# Resource measurements with the image already present. Page cache is dropped first so that
# reclaimable file cache from the image pull is reported apart from anonymous memory.
compile_rounds() {
    sudo -u nobody env PYTHONPATH="$stage" /usr/bin/python3 "$stage/ci-compile-rounds.py" "$stage" "$image" "$@"
}
sampled() {
    local label=$1 out stop
    shift
    out=$(mktemp "$RUNNER_TEMP/citewise-sample.XXXXXX")
    stop="$out.stop"
    sudo python3 ../deploy/latex/ci-measure-resources.py sample "$uid" "$out" "$stop" &
    local sampler=$!
    local status=0
    "$@" || status=$?
    sudo touch "$stop"
    wait "$sampler"
    printf '{"phase":"%s","exit_status":%s,"sample":%s}\n' "$label" "$status" "$(cat "$out")"
    return "$status"
}
drop_caches() { sync; echo 3 | sudo tee /proc/sys/vm/drop_caches >/dev/null; }
drop_caches
measure snapshot steady_idle_after_cache_drop "$uid"
sampled first_compiles_after_cache_drop compile_rounds 1 cold_cache
sampled steady_state_compiles compile_rounds 3 warm
measure snapshot steady_state_end "$uid"

# A constrained repeat comparable to a 1 vCPU host with about 737 MiB available: the rootless
# daemon and its containers share 512 MiB without swap, and everything is pinned to one CPU.
sudo systemctl set-property --runtime "user@$uid.service" MemoryMax=512M MemorySwapMax=0 AllowedCPUs=0
sudo systemctl set-property --runtime citewise-latex.service AllowedCPUs=0
drop_caches
measure snapshot constrained_start "$uid"
load_dir=$(mktemp -d "$RUNNER_TEMP/citewise-index-load.XXXXXX")
PYTHONPATH="$PWD" taskset -c 0 python ../deploy/latex/ci-index-load.py "$load_dir" &
load_pid=$!
trap 'stop_load; sudo journalctl -u citewise-latex.service -n 20 --no-pager; sudo systemctl stop citewise-latex.socket citewise-latex.service' EXIT
for delay in {1..20}; do
    if test -f "$load_dir/ready"; then break; fi
    sleep 1
done
test -f "$load_dir/ready"
# A failure here is a capacity finding for the constrained host, reported rather than hidden.
sampled constrained_compiles_with_indexing compile_rounds 2 constrained || echo "Constrained compiles failed"
stop_load
trap 'sudo journalctl -u citewise-latex.service -n 20 --no-pager; sudo systemctl stop citewise-latex.socket citewise-latex.service' EXIT
measure snapshot constrained_end "$uid"
echo "Constrained out-of-memory kills: $(sudo awk '$1 == "oom_kill" {print $2}' "/sys/fs/cgroup/user.slice/user-$uid.slice/user@$uid.service/memory.events")"
