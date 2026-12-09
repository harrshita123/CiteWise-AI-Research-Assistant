"""Local compiler service. The caller sends files over a permission-controlled Unix socket."""

import argparse
import asyncio
import base64
import json
import os
import socket
import subprocess

from .compile_queue import CompileQueue, CompileQueueFull
from .orchestra_compiler import CompileFailed, compile_pdf_with_log, compiler_available
from .writing_errors import WritingProviderError


MAX_REQUEST = 16 * 1024 * 1024
MAX_RESPONSE = 15 * 1024 * 1024
TRANSFER_SECONDS = 5
REQUEST_SECONDS = 170
READY, BUSY = b"R", b"B"


def encode_packet(data, maximum):
    payload = json.dumps(data, ensure_ascii=True, separators=(",", ":")).encode()
    if len(payload) > maximum:
        raise WritingProviderError("latex_bundle_too_large")
    return len(payload).to_bytes(4, "big") + payload


def packet_size(header, maximum):
    count = int.from_bytes(header, "big")
    if len(header) != 4 or not 0 < count <= maximum:
        raise WritingProviderError("latex_invalid_packet")
    return count


def request_compile(files, image, path):
    if len(files) > 32 or sum(map(len, files.values())) > 11 * 1024 * 1024:
        raise WritingProviderError("latex_bundle_too_large")
    packet = encode_packet({"image": image, "files": {name: base64.b64encode(body).decode() for name, body in files.items()}},
                           MAX_REQUEST)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(REQUEST_SECONDS)
            client.connect(path)
            with client.makefile("rb") as incoming:
                ready = incoming.read(1)
                if ready == BUSY:
                    raise CompileQueueFull()
                if ready != READY:
                    raise WritingProviderError("latex_sandbox_unavailable")
                client.sendall(packet)
                size = packet_size(incoming.read(4), MAX_RESPONSE)
                payload = incoming.read(size)
                if len(payload) != size:
                    raise WritingProviderError("latex_invalid_packet")
                response = json.loads(payload)
        if error := response.get("error"):
            if error in {"latex_compile_failed", "invalid_compiled_pdf", "latex_runtime_failed"}:
                raise CompileFailed(error, response.get("log", ""))
            raise WritingProviderError(error)
        pdf = base64.b64decode(response["pdf"], validate=True)
        if not pdf.startswith(b"%PDF-") or len(pdf) > 8_388_608:
            raise CompileFailed("invalid_compiled_pdf")
        return pdf, response["log"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise WritingProviderError("latex_sandbox_unavailable") from None


class LatexWorker:
    def __init__(self, image, workdir, *, rootless):
        self.image = image
        self.workdir = workdir
        self.rootless = rootless
        self.queue = CompileQueue(concurrency=1, waiting=2)

    async def __call__(self, incoming, outgoing):
        try:
            async with self.queue.slot():
                if incoming.at_eof():
                    return
                outgoing.write(READY)
                await self.respond(incoming, outgoing)
        except CompileQueueFull:
            outgoing.write(BUSY)
        except (OSError, TimeoutError):
            pass
        finally:
            try:
                await asyncio.wait_for(outgoing.drain(), TRANSFER_SECONDS)
            except (OSError, TimeoutError):
                pass
            outgoing.close()

    async def respond(self, incoming, outgoing):
        try:
            async with asyncio.timeout(TRANSFER_SECONDS):
                size = packet_size(await incoming.readexactly(4), MAX_REQUEST)
                request = json.loads(await incoming.readexactly(size))
            if request["image"] != self.image:
                raise WritingProviderError("latex_image_mismatch")
            files = request["files"]
            if not isinstance(files, dict) or not 1 <= len(files) <= 32 or "manuscript.tex" not in files:
                raise WritingProviderError("latex_invalid_bundle")
            files = {name: base64.b64decode(data, validate=True) for name, data in files.items()}
            if sum(map(len, files.values())) > 11 * 1024 * 1024:
                raise WritingProviderError("latex_bundle_too_large")
            pdf, log = await asyncio.to_thread(compile_pdf_with_log, files, self.image, self.workdir, rootless=self.rootless)
            response = {"pdf": base64.b64encode(pdf).decode(), "log": log}
        except CompileFailed as error:
            response = {"error": error.category, "log": error.log}
        except WritingProviderError as error:
            response = {"error": error.category}
        except (ValueError, KeyError, TypeError, asyncio.IncompleteReadError, TimeoutError):
            response = {"error": "latex_invalid_bundle"}
        outgoing.write(encode_packet(response, MAX_RESPONSE))
        await asyncio.wait_for(outgoing.drain(), TRANSFER_SECONDS)


async def serve(worker):
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("LaTeX worker requires one systemd listening socket")
    listener = socket.socket(fileno=3)
    if listener.family != socket.AF_UNIX or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        raise SystemExit("LaTeX worker requires a Unix listening socket")
    async with await asyncio.start_unix_server(worker, sock=listener) as server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-rootful", action="store_true", help="Allow the isolated staging Docker daemon")
    options = parser.parse_args()
    image = os.environ.get("ORCHESTRA_LATEX_IMAGE", "")
    workdir = os.environ["ORCHESTRA_LATEX_WORKDIR"]
    if os.getuid() == 0 or not compiler_available(image):
        raise SystemExit("LaTeX worker requires a dedicated non-root account and a digest-pinned image")
    if not options.staging_rootful:
        fields = ("{{json .ServerErrors}}", "{{json .SecurityOptions}}", "{{.CgroupVersion}}", "{{.CgroupDriver}}",
                  "{{.MemoryLimit}}", "{{.SwapLimit}}", "{{.CPUCfsQuota}}", "{{.PidsLimit}}")
        result = subprocess.run(["docker", "info", "--format", "|".join(fields)],
                                capture_output=True, text=True, timeout=10, check=True)
        errors, _, rest = result.stdout.strip().partition("|")
        # `docker info --format` exits 0 when the daemon is unreachable and reports the failure only in ServerErrors,
        # so an unreachable daemon is named as such instead of being reported as missing capabilities.
        if json.loads(errors or "null"):
            raise SystemExit("LaTeX worker cannot reach the rootless Docker daemon at DOCKER_HOST"
                             " (missing: docker_daemon_unreachable). Check that the unit exposes the daemon socket.")
        security, _, limits = rest.partition("|")
        labels = ("cgroup_version", "cgroup_driver", "memory", "swap", "cpu_quota", "pids")
        expected = ("2", "systemd", "true", "true", "true", "true")
        actual = limits.split("|")
        missing = [name for index, (name, value) in enumerate(zip(labels, expected))
                   if index >= len(actual) or actual[index] != value]
        if "name=rootless" not in (json.loads(security) or []):
            missing.append("rootless")
        if missing:
            raise SystemExit("LaTeX worker requires rootless Docker with systemd cgroups v2 and enforced resource limits"
                             f" (missing: {', '.join(missing)})")
    present = subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, timeout=10)
    if present.returncode:
        raise SystemExit("The pinned LaTeX image must be preloaded in the compiler runtime")
    asyncio.run(serve(LatexWorker(image, workdir, rootless=not options.staging_rootful)))


if __name__ == "__main__":
    main()
