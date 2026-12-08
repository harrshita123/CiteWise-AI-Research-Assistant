# PDF compilation on the production server

CiteWise compiles PDFs (formatted previews and PDF export) in a throwaway container, never with TeX on the host. The
container has no network, a read-only root, all capabilities dropped, `no-new-privileges`, at most 48 processes,
384 MB memory, one CPU, an 8 MB file-size limit, a 40 MB `/tmp`, a 40-second timeout, `-no-shell-escape` and
`openin_any=p`/`openout_any=p`. Compilation goes through a bounded queue: `ORCHESTRA_LATEX_CONCURRENCY` jobs at once
(default 1) and `ORCHESTRA_LATEX_QUEUE` waiting (default 2); further requests get HTTP 429 with `Retry-After`.

## Measured requirements (8 December 2026)

Measured with `backend/benchmarks/latex/measure_compile.py` inside a Colima VM limited to 2 CPUs and 2 GB RAM
(Apple M3 host), with the production container flags. The manuscript is an 8-section paper with a 10-row table.

| Image | Disk (unpacked) | Download | Median compile (3 pdfLaTeX passes) | Peak memory per compile | 3 at once |
| --- | --- | --- | --- | --- | --- |
| `texlive/texlive:latest-medium` (current pin) | 3.2 GB | 919 MB | 0.46 s | 37 to 39 MB | 0.75 s, all succeeded |
| `citewise-latex` from `deploy/latex/Dockerfile` | 1.8 GB | 466 MB | 0.40 s | 31 MB | 0.69 s, all succeeded |

On a 1 vCPU VPS expect compile times several times longer (single-core speed and no parallelism); the 40-second
timeout leaves a wide margin. Memory is not the constraint: one compile needs about 40 MB, and the container cap is
384 MB. The Docker engine itself (dockerd and containerd) needs roughly 60 to 100 MB resident and the image disk space.

## Recommendation for the 2 GB Vultr VPS

1. Use the minimal image (`docker build -t citewise-latex:2026.12 deploy/latex`), push it to a registry the server can
   pull from (or `docker save | ssh ... docker load`), and pin it by digest in `ORCHESTRA_LATEX_IMAGE`
   (`registry/citewise-latex@sha256:...`; the application refuses unpinned images).
2. Keep `ORCHESTRA_LATEX_CONCURRENCY=1` and `ORCHESTRA_LATEX_QUEUE=2`. With one Uvicorn worker, the embedding model
   and an indexing job as the memory peak, one 384 MB sandbox at a time keeps the existing services safe.
3. Check before installing (read-only, run by the owner on the server):

       nproc; free -m; swapon --show; df -h / ; docker --version || echo "no docker"; systemctl is-active citewise caddy

   Proceed if at least 2.5 GB of disk is free and swap is at least 1 GB. If Docker is not installed, installing it is a
   change to production and needs approval.
4. If the server cannot take Docker or the disk space, keep PDF compilation off on the VPS (the application reports PDF
   export as unavailable and LaTeX source, BibTeX, DOCX and Markdown still work) and compile on a separate small worker
   with the same image, or let authors compile the LaTeX source archive themselves. No new infrastructure is needed for
   the source-archive route.

Nothing here has been installed on the production server.

## Manual release source and rollback

The originality and formatting feature branch targets the [college repository](https://github.com/harrshita123/CiteWise-AI-Research-Assistant).
Production is still running the previous application release. Its manual source marker currently points to a separate
repository. Leave that marker in place while release gates remain open.

For an approved cutover, fetch the reviewed release commit from the college repository into an authenticated operator
checkout and record its exact frontend and backend revisions. Preserve the current release directories, Caddy
configuration, service overrides, restricted settings backup, and `/etc/citewise/release-source.conf` in the
rollback checkpoint. Change just the release-source marker to the college repository alongside the approved release.
Restore the backed-up marker and release configuration if the cutover fails. Switching the source marker does not
require a deployment or a server-side GitHub credential by itself.

Before enabling compilation on Vultr, validate either a rootless compiler runtime or a restricted compilation
service through the actual application account. Avoid giving it a rootful Docker socket. Confirm the pinned image,
network isolation, memory and timeout caps, queue behavior, authorization, and destination storage in staging.
