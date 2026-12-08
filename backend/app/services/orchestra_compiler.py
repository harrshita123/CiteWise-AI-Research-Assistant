"""Optional container-only LaTeX compilation. The application never runs host TeX."""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from .writing_errors import WritingProviderError


def compiler_available(image, service_socket=""):
    if not image or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]+@sha256:[a-f0-9]{64}", image):
        return False
    if service_socket:
        try:
            return stat.S_ISSOCK(Path(service_socket).stat().st_mode)
        except OSError:
            return False
    return bool(shutil.which("docker"))


class CompileFailed(WritingProviderError):
    """Compilation failed; ``log`` is the LaTeX log (bounded) so the failure can be reported precisely."""

    def __init__(self, category, log=""):
        super().__init__(category)
        self.log = log


def compile_pdf(files, image, workdir=None, *, service_socket=""):
    return compile_pdf_with_log(files, image, workdir, service_socket=service_socket)[0]


def compile_pdf_with_log(files, image, workdir=None, *, service_socket="", rootless=False):
    if not compiler_available(image, service_socket):
        raise WritingProviderError("latex_sandbox_unavailable")
    if service_socket:
        from .latex_worker import request_compile

        return request_compile(files, image, service_socket)
    docker = shutil.which("docker")
    name = "citewise-latex-" + uuid4().hex
    if workdir:
        Path(workdir).mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="citewise-latex-", dir=workdir or None) as folder:
        root = Path(folder)
        incoming, outgoing = root / "in", root / "out"
        incoming.mkdir(mode=0o755)
        outgoing.mkdir()
        compiler_uid = os.getuid()
        compiler_gid = os.getgid()
        if compiler_uid == 0:
            compiler_uid = compiler_gid = 65534
            os.chown(outgoing, compiler_uid, compiler_gid)
        for relative, data in files.items():
            if not re.fullmatch(r"(?:figures/)?[A-Za-z0-9_.-]+", relative) or relative.rsplit("/", 1)[-1] in {".", ".."}:
                raise WritingProviderError("invalid_export_filename")
            target = incoming / relative
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o644)
        command = [docker, "run", "--rm", "--pull=never", "--name", name, "--network=none",
                   "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                   "--pids-limit=48", "--memory=384m", "--memory-swap=384m", "--cpus=1", "--log-driver=none",
                   "--ulimit", "fsize=8388608:8388608", "--tmpfs", "/tmp:rw,nosuid,nodev,size=40m",
                   "--user", "0:0" if rootless else f"{compiler_uid}:{compiler_gid}", "--env", "HOME=/tmp",
                   "--env", "openin_any=p", "--env", "openout_any=p", "--env", "shell_escape=f",
                   "--mount", f"type=bind,source={incoming},target=/src,readonly",
                   "--mount", f"type=bind,source={outgoing},target=/out",
                   "--entrypoint", "/usr/bin/timeout", image, "--kill-after=2s", "40s", "/bin/sh", "-c",
                   "cp -R /src/. /tmp/ && cd /tmp && { "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null && "
                   "{ if grep -q '\\\\bibdata' manuscript.aux; then bibtex manuscript >/dev/null; [ $? -le 1 ]; fi; } && "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null && "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex >/dev/null; }; "
                   "status=$?; head -c 400000 manuscript.log > /out/manuscript.log 2>/dev/null; "
                   "if [ -f manuscript.blg ]; then head -c 60000 manuscript.blg >> /out/manuscript.log; fi; "
                   "if [ $status -eq 0 ]; then cp manuscript.pdf /out/manuscript.pdf; fi; exit $status"]
        try:
            completed = subprocess.run(command, timeout=40, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run([docker, "rm", "-f", name], timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (subprocess.TimeoutExpired, OSError):
                pass
            raise WritingProviderError("latex_timeout") from None
        except OSError:
            raise WritingProviderError("latex_sandbox_unavailable") from None
        log_file = outgoing / "manuscript.log"
        log = log_file.read_text(errors="replace")[:460_000] if log_file.is_file() and not log_file.is_symlink() else ""
        result = outgoing / "manuscript.pdf"
        if completed.returncode in {125, 126, 127} and not log:
            # The container never ran (for example an invisible bind-mount source): report the runtime's own error.
            detail = (completed.stderr or b"").decode(errors="replace").strip()[-1500:]
            raise CompileFailed("latex_runtime_failed", f"container runtime exit {completed.returncode}: {detail}")
        if completed.returncode in {124, 137}:
            raise WritingProviderError("latex_timeout" if completed.returncode == 124 else "latex_resource_limit")
        if completed.returncode or not result.is_file() or result.is_symlink() or result.stat().st_size > 8_388_608:
            raise CompileFailed("latex_compile_failed", log)
        data = result.read_bytes()
        if not data.startswith(b"%PDF-"):
            raise CompileFailed("invalid_compiled_pdf", log)
        return data, log
