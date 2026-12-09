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

## Rootless runtime measurements in CI (9 December 2026)

The required `Probe the rootless compiler on AMD64 staging` step in Research Studio CI builds the image from
`deploy/latex/Dockerfile`, runs it under a rootless Docker daemon owned by a separate systemd user, and records cgroup v2
figures (`deploy/latex/ci-measure-resources.py`) for the user service (`rootless runtime`: dockerd, containerd,
rootlesskit and the compiler containers), the worker service and each compiler container. Measured on the GitHub
amd64 runner for commit `52fa8eb` (image with Cyrillic support); the fixtures are short IEEE and LNCS manuscripts.

| Phase | Rootless runtime | Worker | Compiler container (peak) |
| --- | --- | --- | --- |
| Daemon started | 63.2 MiB anonymous, 70.1 MiB total | | |
| Image pulled | 93.4 MiB anonymous, 1,696.2 MiB reclaimable file cache | | |
| Idle after dropping caches | 105.1 MiB anonymous, 110.6 MiB total | 12.2 MiB anonymous | |
| First compiles after the cache drop (IEEE 0.87 s, LNCS 0.67 s) | peak 131.8 MiB anonymous, 164.4 MiB total | peak 45.6 MiB | 21.8 MiB anonymous, 35.9 MiB total |
| Warm compiles (IEEE 0.68 to 0.72 s, LNCS 0.66 to 0.67 s) | peak 132.4 MiB anonymous, 166.4 MiB total | peak 46.4 MiB | 22.0 MiB anonymous, 23.8 MiB total |
| Constrained: runtime capped at 512 MiB, no swap, one CPU shared with a PDF indexing job (IEEE 1.38 to 1.68 s, LNCS 1.37 to 1.39 s) | peak 112.5 MiB anonymous, 144.9 MiB total | peak 45.5 MiB | 22.0 MiB anonymous, 35.4 MiB total |

No swap-in or swap-out pages and no out-of-memory kills occurred in any phase. The indexing load peaked at about 160
to 205 MB resident. The 40-second timeout stopped a non-terminating document, removed its container and the worker
compiled the next document in 0.74 s; a stalled client and a full queue were recovered or refused as designed.

**Sufficiency for the 2 GB Vultr host (assessment, not a measurement on that host).** One compile at a time adds about
105 to 120 MiB of anonymous memory at idle and about 170 to 200 MiB at peak (runtime, worker and one container). The
last production snapshot showed 737 MB available, 38 GB free disk and 5.3 GB swap, so steady state fits with roughly
500 MB to spare on that snapshot, and the constrained run shows compilation keeps working beside indexing within a
512 MiB cap. The image needs about 1.8 GB of disk. Pulling it fills about 1.7 GB of page cache, which the kernel can
reclaim but which will displace cached application files; pull during a quiet period. Not verified: the pull under
memory pressure, the production kernel's rootless support and the real application's peaks on that host. Repeat the
staging acceptance procedure on the target before enabling compilation; nothing here was installed on production.

## Restricted compiler staging

The application can now submit bounded bundles over a Unix socket owned by `root:citewise` with mode 0660.
The systemd worker runs as `citewise-latex` and writes to its own 0700 scratch directory. The worker accepts
only the preloaded image digest configured by the operator. It runs one job, permits two waiting requests,
and refuses additional requests. The API translates a full queue to HTTP 429 with `Retry-After`.

The staging test used a 2 GiB ARM64 Linux VM, the existing local Docker daemon, and separate OS service
accounts. The application account compiled each publication template three times through the socket.
An unrelated account was denied access to the compiler socket, and the application account was denied
access to the Docker socket. IEEE produced a five-page, two-column PDF and Springer produced an eight-page,
single-column PDF. Both passed the layout checks, and worker scratch directories were removed.

| Measurement | Observed result |
| --- | ---: |
| Median app-to-worker round trip, IEEE | 0.421 s |
| Median app-to-worker round trip, Springer | 0.421 s |
| Total time for the six-run client batch | 2.639 s |
| Largest individual container cgroup memory peak | 31.76 MiB |
| Largest sampled compiler worker memory | 22.55 MiB |
| Combined peak sampled anonymous memory, worker, Docker, containerd and active sandbox | 116.10 MiB |
| Combined peak sampled cgroup memory, including cache | 1,219.79 MiB |

Every sandbox reported one CPU, 384 MiB of memory, zero container swap, and a 48-process cap. The combined
anonymous baseline was 71.51 MiB. The total cgroup figure includes Docker image cache already present before
compilation. GitHub CI independently validates the amd64 image and real IEEE and Springer compilation.
The staging results do not establish resource headroom for the production host under indexing load, or validate
its rootless runtime.

## Staging acceptance procedure

1. Use isolated test data and a 1 vCPU, 2 GB amd64 staging host. Record available RAM, free disk, swap activity,
   and idle service memory. The last production snapshot showed 737 MB available RAM, 38 GB free disk, 5.3 GB swap,
   and no Docker installation. Treat it as a point-in-time snapshot.
2. Build the small image for amd64 from `deploy/latex/Dockerfile` in a build environment. Test the exact
   image and publish it to an approved registry. Pull by digest into the dedicated compiler runtime.
   Set `ORCHESTRA_LATEX_IMAGE` to that verified `name@sha256:…` reference.
3. Provision a private rootless Docker service owned by a non-login `citewise-latex` account with its own
   home and subordinate UID and GID ranges. Use systemd with cgroups v2 and delegate the controllers for
   memory, swap, CPU and process limits. The worker refuses a runtime that reports it cannot enforce
   these restrictions. The staged rootful override is for disposable test environments only.
   [Docker rootless setup](https://docs.docker.com/engine/security/rootless/)
4. Use one serving process for the in-process compile queue, with `ORCHESTRA_LATEX_CONCURRENCY=1` and
   `ORCHESTRA_LATEX_QUEUE=2`. Use a private scratch directory. Confirm that the fourth concurrent request
   receives HTTP 429 and `Retry-After`, the 40-second timeout releases a slot and removes the container,
   and the compiler receives only job-specific mounts. Confirm the application cannot access the runtime socket.
5. Run `PYTHONPATH=.:tests python -m unittest test_publication_formatting.RealCompilationTests -v` from
   `backend` with the verified image. Test both preview and PDF download with an authenticated fixture owner.
   Confirm another account cannot fetch those files. Check resolved citations, figures, layout, temporary-file
   cleanup, and stable backend health while a normal indexing job is active.
6. Verify that rolling back the compiler leaves LaTeX source, BibTeX, DOCX, and Markdown exports available.

## Approved production installation and rollback

1. Preserve a checkpoint of the application release, backend environment, and existing service configuration.
   Use the reviewed release's `deploy/latex/citewise-latex.service` and `deploy/latex/citewise-latex.socket`
   under `/etc/systemd/system`. Confirm the compiler can traverse the deployed code path without access to
   application credentials. Keep the application account outside every Docker-access group.
2. Create `/etc/citewise/latex.env` as root with mode 0600. Set `DOCKER_HOST` to the private rootless Unix
   socket and `ORCHESTRA_LATEX_IMAGE` to the pre-pulled image digest. Leave the service's private scratch
   directory configured by its unit. Keep the worker environment separate from the API environment.
   The unit hides `/home` and `/run/user` (`ProtectHome=tmpfs`), so add the drop-in
   `/etc/systemd/system/citewise-latex.service.d/docker-socket.conf` with `[Service]` and
   `BindPaths=/run/user/<compiler uid>/docker.sock`. Without it the worker stops with `docker_daemon_unreachable`.
3. Reload units and start `citewise-latex.socket`. Start the service once to preflight the runtime and image.
   Verify the application identity can connect to the compiler socket and cannot connect to the Docker socket.
4. Set the same `ORCHESTRA_LATEX_IMAGE` digest and `ORCHESTRA_LATEX_SOCKET=/run/citewise-latex.sock` in the
   backend environment. Use one API worker with `ORCHESTRA_LATEX_CONCURRENCY=1` and
   `ORCHESTRA_LATEX_QUEUE=2`. Then restart the API and repeat authenticated preview and PDF export smoke tests.
5. To roll back, restore the previous backend settings and restart the API. Keep `ORCHESTRA_LATEX_IMAGE` empty
   if the previous release had compilation disabled. Stop the compiler socket and worker after rollback.

Production remains untouched pending target-equivalent rootless staging and approval.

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
