"""Cgroup memory and CPU measurements for the disposable AMD64 compiler check (run as root).

snapshot LABEL UID            print one JSON line for the rootless runtime and the worker
sample UID OUTPUT STOPFILE    sample every 50 ms until STOPFILE exists, then write peak values to OUTPUT
"""

import json
import sys
from pathlib import Path
from time import monotonic, sleep

CGROUP = Path("/sys/fs/cgroup")
WORKER = CGROUP / "system.slice/citewise-latex.service"
STAT_KEYS = ("anon", "file", "kernel", "shmem", "sock")


def runtime(uid):
    return CGROUP / f"user.slice/user-{uid}.slice/user@{uid}.service"


def read(path, default=0):
    try:
        text = path.read_text().strip()
    except (FileNotFoundError, PermissionError, OSError):
        return default
    return int(text) if text.isdigit() else default


def stat(group):
    values = {}
    try:
        lines = (group / "memory.stat").read_text().splitlines()
    except OSError:
        return {key: 0 for key in STAT_KEYS}
    for line in lines:
        key, _, value = line.partition(" ")
        if key in STAT_KEYS:
            values[key] = int(value)
    return values


def cpu_usec(group):
    try:
        return next(int(line.split()[1]) for line in (group / "cpu.stat").read_text().splitlines()
                    if line.startswith("usage_usec"))
    except (OSError, StopIteration):
        return 0


def events(group):
    try:
        return {key: int(value) for key, value in
                (line.split() for line in (group / "memory.events").read_text().splitlines())}
    except OSError:
        return {}


def vmstat():
    rows = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    return {key: int(rows[key]) for key in ("pswpin", "pswpout")}


def available_mib():
    with open("/proc/meminfo") as info:
        return next(int(line.split()[1]) for line in info if line.startswith("MemAvailable:")) // 1024


def mib(value):
    return round(value / 1048576, 1)


def group_view(group):
    memory = stat(group)
    return {"current_mib": mib(read(group / "memory.current")), "peak_mib": mib(read(group / "memory.peak")),
            "swap_mib": mib(read(group / "memory.swap.current")),
            **{f"{key}_mib": mib(value) for key, value in memory.items()},
            "cpu_seconds": round(cpu_usec(group) / 1e6, 2),
            "oom_kill": events(group).get("oom_kill", 0)}


def snapshot(label, uid):
    print(json.dumps({"snapshot": label, "rootless_runtime": group_view(runtime(uid)), "worker": group_view(WORKER),
                      "swap_pages": vmstat(), "host_available_mib": available_mib()}), flush=True)


def containers(uid):
    return [path for path in runtime(uid).rglob("docker-*.scope") if path.is_dir()]


def sample(uid, output, stop):
    root, peak, started = runtime(uid), {}, monotonic()
    swap_before, cpu_before = vmstat(), cpu_usec(root)
    seen, samples = set(), 0
    while not Path(stop).exists():
        values = {"runtime_current": read(root / "memory.current"), "runtime_anon": stat(root).get("anon", 0),
                  "worker_current": read(WORKER / "memory.current")}
        for scope in containers(uid):
            seen.add(scope.name)
            memory = stat(scope)
            values["container_current"] = max(values.get("container_current", 0), read(scope / "memory.current"))
            values["container_anon"] = max(values.get("container_anon", 0), memory.get("anon", 0))
            values["container_file"] = max(values.get("container_file", 0), memory.get("file", 0))
        for key, value in values.items():
            peak[key] = max(peak.get(key, 0), value)
        samples += 1
        sleep(0.05)
    swap_after = vmstat()
    Path(output).write_text(json.dumps({
        "seconds": round(monotonic() - started, 1), "samples": samples, "containers_seen": len(seen),
        **{f"peak_{key}_mib": mib(value) for key, value in sorted(peak.items())},
        "runtime_cpu_seconds": round((cpu_usec(root) - cpu_before) / 1e6, 2),
        "swap_in_pages": swap_after["pswpin"] - swap_before["pswpin"],
        "swap_out_pages": swap_after["pswpout"] - swap_before["pswpout"],
        "runtime_oom_kill": events(root).get("oom_kill", 0)}))


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    if command == "snapshot":
        snapshot(*arguments)
    elif command == "sample":
        sample(*arguments)
    else:
        raise SystemExit(f"unknown command {command}")
