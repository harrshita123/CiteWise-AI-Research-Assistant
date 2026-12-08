"""Synthetic PDF indexing load for the disposable AMD64 compiler check."""

import resource
import sys
from pathlib import Path
from time import monotonic

import pymupdf
from tokenizers import Tokenizer, models, pre_tokenizers

from app.repositories.vectors import VectorRepository
from app.services.pdf_processing import create_chunks, extract_pages


def available_kib():
    with open("/proc/meminfo") as info:
        return next(int(line.split()[1]) for line in info if line.startswith("MemAvailable:"))


def main(directory):
    with pymupdf.open() as document:
        for number in range(10):
            page = document.new_page()
            page.insert_textbox((40, 45, 550, 700),
                                f"Study {number + 1}\n" + "Synthetic indexing fixture. " * 150)
        content = document.tobytes()
    tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    vectors = VectorRepository(directory / "vectors")
    cutoff = monotonic() + 105
    baseline = minimum = available_kib()
    rounds = 0
    while not (directory / "stop").exists() and monotonic() < cutoff:
        _, pages = extract_pages(content, 20, 100_000)
        chunks = create_chunks(pages, tokenizer)
        vectors.save("ci-fixture", "synthetic", chunks, [[1.0, 0.0] for _ in chunks])
        assert len(vectors.preview("ci-fixture", "synthetic", 0, 1)) == 1
        if rounds == 1:  # Ensure one write happened after the compiler was allowed to start.
            (directory / "ready").touch()
        rounds += 1
        minimum = min(minimum, available_kib())
    usage = resource.getrusage(resource.RUSAGE_SELF)
    assert rounds >= 2
    print(f"PDF indexing rounds={rounds} peak_rss_kib={usage.ru_maxrss} "
          f"cpu_seconds={usage.ru_utime + usage.ru_stime:.2f} "
          f"runner_available_kib_initial={baseline} minimum={minimum}", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
