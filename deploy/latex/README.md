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

The follow-up measurement used the same small ARM64 image
(`sha256:9fc55389d95a1ff6a185aab00133bfbbd81dfbf6d3368c735a73f3dea05c11bb`) and manuscript fixture.

| Template | Single-job runs | Median wall time | Largest single-job cgroup memory peak |
| --- | ---: | ---: | ---: |
| IEEE Conference | 3 of 3 passed | 0.49 s | 30.4 MiB |
| Springer LNCS | 3 of 3 passed | 0.44 s | 30.3 MiB |

These local measurements cover the container only. Measure the runtime overhead, available memory, swap activity,
and application latency on an amd64 staging host with the production CPU and RAM profile before planning cutover.

## Staging acceptance procedure

1. Use isolated test data and a 1 vCPU, 2 GB amd64 staging host. Record available RAM, free disk, swap activity,
   and idle service memory. The last production snapshot showed 737 MB available RAM, 38 GB free disk, 5.3 GB swap,
   and no Docker installation. Treat it as a point-in-time snapshot.
2. Build the small image for amd64 from `deploy/latex/Dockerfile` in a build environment. Test the exact
   image and publish it to an approved registry. Pull by digest into the dedicated compiler runtime.
   Set `ORCHESTRA_LATEX_IMAGE` to that verified `name@sha256:…` reference.
3. Run the compiler under its own non-login service identity with a private rootless runtime. Restrict the
   application to a compilation interface that accepts a job bundle and returns bounded PDF and log
   artifacts. Keep the runtime socket and container CLI inaccessible to the application account. The current
   inline adapter invokes Docker directly, so a restricted adapter or equivalent runtime authorization must be
   implemented and verified before enabling compilation on a shared host.
4. Use one serving process for the in-process compile queue, with `ORCHESTRA_LATEX_CONCURRENCY=1` and
   `ORCHESTRA_LATEX_QUEUE=2`. Use a private scratch directory. Confirm that the fourth concurrent request
   receives HTTP 429 and `Retry-After`, the 40-second timeout releases a slot and removes the container,
   and the compiler receives only job-specific mounts. Confirm the application cannot access the runtime socket.
5. Run `PYTHONPATH=.:tests python -m unittest test_publication_formatting.RealCompilationTests -v` from
   `backend` with the verified image. Test both preview and PDF download with an authenticated fixture owner.
   Confirm another account cannot fetch those files. Check resolved citations, figures, layout, temporary-file
   cleanup, and stable backend health while a normal indexing job is active.
6. Before an approved rollout, preserve the release config and previous artifacts. Clearing
   `ORCHESTRA_LATEX_IMAGE` disables compilation and leaves LaTeX source, BibTeX, DOCX, and Markdown exports
   available. Verify that rollback in staging.

Production compilation remains disabled pending an approved integration and staging acceptance.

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

Before enabling compilation on Vultr, validate the restricted compilation path through the actual
application account and repeat the staging acceptance procedure with the approved release artifacts.
