"""Compile every staged fixture ROUNDS times through the restricted socket and print one JSON line."""

import json
import sys
from pathlib import Path
from time import monotonic

from app.services.orchestra_compiler import compile_pdf

stage, image, rounds, label = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
timings = {}
for _ in range(rounds):
    for directory in sorted((Path(stage) / "fixtures").iterdir()):
        files = {str(path.relative_to(directory)): path.read_bytes() for path in directory.rglob("*") if path.is_file()}
        start = monotonic()
        assert compile_pdf(files, image, service_socket="/run/citewise-latex.sock").startswith(b"%PDF-")
        timings.setdefault(directory.name, []).append(round(monotonic() - start, 3))
print(json.dumps({"compiles": label, "seconds": timings}), flush=True)
