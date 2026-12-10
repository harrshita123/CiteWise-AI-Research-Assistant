"""Supervise a private reverse SSH forward using an end-to-end heartbeat."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import time

HEARTBEAT = "citewise-ollama-ready"
REMOTE_CHECK = r'''
set -eu
while :; do
  runuser -u citewise -- curl -fsS --max-time 4 -o /dev/null \
    "http://127.0.0.1:$1/api/tags" || exit 75
  printf '%s\n' citewise-ollama-ready
  sleep 15
done
'''


def event(name, **fields):
    print(json.dumps({"event": name, **fields}), flush=True)


def watch(command, deadline=38):
    with subprocess.Popen(command, stdout=subprocess.PIPE, start_new_session=True) as session:
        began = last = time.monotonic()
        healthy = False
        pending = b""
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(session.stdout, selectors.EVENT_READ)
                while ready.select(max(0, deadline - (time.monotonic() - last))):
                    block = os.read(session.stdout.fileno(), 4096)
                    if not block:
                        return "ssh_closed", time.monotonic() - began, healthy
                    pending += block
                    *lines, pending = pending.split(b"\n")
                    if len(pending) > 4096:
                        return "unexpected_ssh_output", time.monotonic() - began, healthy
                    if HEARTBEAT.encode() in lines:
                        last = time.monotonic()
                        if not healthy:
                            event("forward_ready", connect_seconds=round(last - began, 2))
                        healthy = True
                    elif time.monotonic() - last >= deadline:
                        break
            return "heartbeat_timeout", time.monotonic() - began, healthy
        finally:
            if session.poll() is None:
                session.terminate()
                try:
                    session.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    session.kill()


def stop(_signum, _frame):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ssh_host", help="Existing, trusted SSH host or alias")
    parser.add_argument("lock", type=Path, help="Lock path in a private directory")
    parser.add_argument("--remote-port", type=int, default=11435, choices=range(1024, 65536), metavar="PORT")
    parser.add_argument("--local-port", type=int, default=11434, choices=range(1024, 65536), metavar="PORT")
    args = parser.parse_args()
    os.umask(0o077)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    socket = subprocess.run(["/bin/launchctl", "getenv", "SSH_AUTH_SOCK"], capture_output=True, text=True).stdout.strip()
    if socket:
        os.environ["SSH_AUTH_SOCK"] = socket
    command = ["/usr/bin/ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=8", "-o", "ExitOnForwardFailure=yes",
               "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
               "-o", "ControlMaster=no", "-o", "ControlPath=none",
               "-R", f"127.0.0.1:{args.remote_port}:127.0.0.1:{args.local_port}", "--", args.ssh_host,
               f"sh -c {shlex.quote(REMOTE_CHECK)} citewise-tunnel {args.remote_port}"]
    with args.lock.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            event("duplicate_supervisor")
            return
        delay = 2
        while True:
            event("connecting")
            reason, seconds, healthy = watch(command)
            # A brief successful probe alone should not reset a flap's backoff.
            if healthy and seconds >= 45:
                delay = 2
            event("reconnecting", reason=reason, session_seconds=round(seconds, 2), backoff_seconds=delay)
            time.sleep(delay)
            delay = min(60, delay * 2)


if __name__ == "__main__":
    main()
