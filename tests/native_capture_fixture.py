"""Build the non-shipping positive loopback fixture once per test process."""

import atexit
import functools
from pathlib import Path
import subprocess
import tempfile


@functools.lru_cache(maxsize=1)
def private_host_fixture():
    parent = Path(tempfile.gettempdir()) / "opencode"
    temp = tempfile.TemporaryDirectory(
        prefix="mydm-capture-fixture-", dir=parent if parent.is_dir() else None)
    atexit.register(temp.cleanup)
    exe = Path(temp.name) / "MyDMNative-PrivateHostFixtures.exe"
    root = Path(__file__).resolve().parents[1]
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(root / "native" / "build.ps1"),
         "-PrivateHostFixtures", "-OutputPath", str(exe)],
        cwd=root, check=True, timeout=360)
    return exe
