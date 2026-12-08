"""Measure sandboxed LaTeX compilation: duration, peak container memory and concurrency (no model, no network).

Usage: .venv/bin/python benchmarks/latex/measure_compile.py <image@sha256:...> [workdir]
Renders a fixed multi-page manuscript in the IEEE Conference and Springer LNCS profiles and compiles it with the
same container flags as app/services/orchestra_compiler.py, reading the cgroup's memory.peak at the end.
"""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.services.publication_templates import manuscript_revision, render_latex  # noqa: E402

BODY = ("Pedometer-based walking interventions in primary care increased physical activity at three to four years, with "
        "nurse-supported groups maintaining about 33 minutes per week more moderate-to-vigorous activity in bouts. ")
PROJECT = {"title": "Long-term maintenance of pedometer-based walking interventions", "topic": "walking", "approved": [], "candidates": [],
           "claims": [], "sections": [{"id": "a", "title": "Abstract", "body": BODY}, {"id": "k", "title": "Keywords", "body": "walking; primary care"}]
           + [{"id": f"s{i}", "title": f"Section {i}", "body": "\n\n".join([BODY * 4] * 3)} for i in range(8)],
           "tables": [{"accepted": True, "title": "Trials", "caption": "", "columns": ["Trial", "Design", "Population", "Outcome"],
                       "rows": [[f"Trial {i}", "Randomised", "Adults 45 to 75", "Steps"] for i in range(10)]}],
           "publication": {"authors": [{"name": "Ada Lovelace", "organization": "Example University", "country": "UK"}],
                           "disclosure_of_interests": "None."}}


def compile_once(files, image, workdir):
    with tempfile.TemporaryDirectory(dir=workdir) as folder:
        root = Path(folder)
        (root / "in" / "figures").mkdir(parents=True)
        (root / "out").mkdir()
        for name, data in files.items():
            (root / "in" / name).write_bytes(data)
        script = ("cp -R /src/. /tmp/ && cd /tmp && pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null"
                  " && pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null"
                  " && pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null;"
                  " status=$?; cat /sys/fs/cgroup/memory.peak > /out/peak 2>/dev/null; exit $status")
        command = [shutil.which("docker"), "run", "--rm", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--pids-limit=48", "--memory=384m", "--cpus=1", "--log-driver=none",
                   "--ulimit", "fsize=8388608:8388608", "--tmpfs", "/tmp:rw,nosuid,nodev,size=40m", "--user", f"{os.getuid()}:{os.getgid()}",
                   "--env", "HOME=/tmp", "--mount", f"type=bind,source={root / 'in'},target=/src,readonly",
                   "--mount", f"type=bind,source={root / 'out'},target=/out", "--entrypoint", "/bin/sh", image, "-c", script]
        started = time.monotonic()
        result = subprocess.run(command, capture_output=True, timeout=120)
        elapsed = time.monotonic() - started
        peak = (root / "out" / "peak").read_text().strip() if (root / "out" / "peak").exists() else ""
        return {"ok": result.returncode == 0, "seconds": round(elapsed, 2), "peak_mb": round(int(peak) / 1048576, 1) if peak.isdigit() else None}


def main():
    image, workdir = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
    report = {"image": image}
    inspect = subprocess.run([shutil.which("docker"), "image", "inspect", image, "--format", "{{.Size}}"], capture_output=True, text=True)
    report["image_size_mb"] = round(int(inspect.stdout.strip()) / 1048576) if inspect.stdout.strip().isdigit() else None
    for template in ("ieee_conference", "springer_lncs"):
        files, _ = render_latex(PROJECT, {}, template, revision=manuscript_revision(PROJECT, 1))
        runs = [compile_once(files, image, workdir) for _ in range(3)]
        report[template] = {"runs": runs, "median_seconds": sorted(row["seconds"] for row in runs)[1],
                            "max_peak_mb": max(row["peak_mb"] or 0 for row in runs)}
        for parallel in (2, 3):
            started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(parallel) as pool:
                rows = list(pool.map(lambda _: compile_once(files, image, workdir), range(parallel)))
            report[template][f"parallel_{parallel}"] = {"wall_seconds": round(time.monotonic() - started, 2),
                                                        "all_ok": all(row["ok"] for row in rows), "peaks_mb": [row["peak_mb"] for row in rows]}
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
