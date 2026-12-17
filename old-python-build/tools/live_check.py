"""Live start+pause check for the CDN test link (never downloads the whole file).

Usage:
    python tools/live_check.py
    python tools/live_check.py "https://.../remote_control.php?..."

The bundled token expires, so pass a fresh URL (or set PYDM_TEST_URL) when it
does.  Override the expected name with PYDM_TEST_NAME.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine

DEFAULT_URL = (
    "https://vcdn.porndd.com/remote_control.php?file="
    "LWkC6x27vEPUSqsr5avVD8YvkdWJ3iNmtrdGCgOHTQvD0TCsyrLUo8pKCJ4_Fe4m-"
    "Rqnsirx3ktrJxHJ3QgDae9n2Cdu4SNnYge6fr6gNzOspQDCNOvxqSXsVSzTGre_"
    "Zjk9STkAWoX9-o-rIieb8xmTm6gGF-pW5wjPy9BtCRFzUpHZPUyQVEPTJXXmDBOpR"
    "nl-JJXv1Md-CnJ_.mp4&acctoken="
    "ZGZjOTA3NzAzODkyNzliYjk5ZmY1YjRiNjBjOTc3ZTNhOWNlMTk5MzU5ZGMwMThj"
    "MTQ5OTBmZjY3YTUwOTQ3NHwxNzk1MDY2MTgxfDIzOTI1MHxwb3JuZGQuY29tfDF8"
    "fDM1OTc2OTFlYTFmMmI4NmVmMzVkOTkyNmRiZWZlNWFh"
)
DEFAULT_NAME = "Emma Choice - Detention JOI Fuck Creampie.mp4"
PROBE_BYTES = 3 * 1024 * 1024


def main() -> int:
    url = (sys.argv[1] if len(sys.argv) > 1 else
           os.environ.get("PYDM_TEST_URL", DEFAULT_URL))
    name = os.environ.get("PYDM_TEST_NAME", DEFAULT_NAME)
    tmp = tempfile.mkdtemp(prefix="mydm-live-")
    engine = DownloadEngine(os.path.join(tmp, "dl"), threads=4, max_concurrent=1,
                            state_path=os.path.join(tmp, "state.sqlite3"))
    task = engine.add(url, filename=name, threads=4)
    passed = False
    try:
        deadline = time.time() + 40
        while time.time() < deadline:
            if task.status == "error":
                print(f"FAILED: {task.error_code}: {task.error}")
                break
            if task.status == "downloading" and task.downloaded >= PROBE_BYTES:
                passed = True
                break
            time.sleep(0.1)
        if not passed:
            return 1

        print("STARTED  filename :", task.filename)
        print("         referer  :", task.headers.get("Referer"))
        print("         size     :", task.total_size, "ranges:", task.support_range)
        print("         fetched  :", task.downloaded, "bytes")

        task.pause()
        time.sleep(0.6)
        settled = task.downloaded
        time.sleep(1.0)
        stable = task.downloaded == settled
        print("PAUSED   status   :", task.status)
        print("         bytes    :", settled, "->", task.downloaded, "stable:", stable)
        passed = stable and task.status == "paused"
    finally:
        task.cancel()
        time.sleep(0.5)
        engine.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
