"""Run licensed batch tools in private working directories."""

import os
from pathlib import Path
import shutil
import signal
import subprocess


def executable(name, override=None):
    path = shutil.which(override or os.environ.get(name.upper(), name))
    if not path:
        raise ValueError(f"cannot find {name} executable")
    # Several Synopsys commands are symlinks to one dispatcher. Keep argv[0].
    return Path(path).absolute()


def run(work, log, command, *, timeout=600):
    path = work / log
    with path.open("x") as stream, subprocess.Popen(
        command, cwd=work, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
    ) as process:
        try:
            code = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            # Terminate the launcher and license-holding child processes together.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
    if code:
        raise RuntimeError(f"{Path(command[0]).name} exited with {code}, inspect {path}")
    return path.read_text(errors="replace")
