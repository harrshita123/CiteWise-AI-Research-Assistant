"""Optional container-only LaTeX compilation. The application never runs host TeX."""
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

from .studio_writing import WritingProviderError


def compiler_available(image):
    return bool(image and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/-]+@sha256:[a-f0-9]{64}", image)
                and shutil.which("docker"))


def compile_pdf(files, image, workdir=None):
    if not compiler_available(image):
        raise WritingProviderError("latex_sandbox_unavailable")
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
                   "--pids-limit=48", "--memory=384m", "--cpus=1", "--log-driver=none",
                   "--ulimit", "fsize=8388608:8388608", "--tmpfs", "/tmp:rw,nosuid,nodev,size=40m",
                   "--user", f"{compiler_uid}:{compiler_gid}", "--env", "HOME=/tmp",
                   "--env", "openin_any=p", "--env", "openout_any=p", "--env", "shell_escape=f",
                   "--mount", f"type=bind,source={incoming},target=/src,readonly",
                   "--mount", f"type=bind,source={outgoing},target=/out",
                   "--entrypoint", "/bin/sh", image, "-ec",
                   "cp -R /src/. /tmp/ && cd /tmp && "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex && "
                   "if grep -q '\\\\bibdata' manuscript.aux; then bibtex manuscript; fi && "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex && "
                   "pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode manuscript.tex && "
                   "cp manuscript.pdf /out/manuscript.pdf"]
        try:
            completed = subprocess.run(command, timeout=40, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            try:
                subprocess.run([docker, "rm", "-f", name], timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (subprocess.TimeoutExpired, OSError):
                pass
            raise WritingProviderError("latex_timeout") from None
        except OSError:
            raise WritingProviderError("latex_sandbox_unavailable") from None
        result = outgoing / "manuscript.pdf"
        if completed.returncode or not result.is_file() or result.is_symlink() or result.stat().st_size > 8_388_608:
            raise WritingProviderError("latex_compile_failed")
        data = result.read_bytes()
        if not data.startswith(b"%PDF-"):
            raise WritingProviderError("invalid_compiled_pdf")
        return data
