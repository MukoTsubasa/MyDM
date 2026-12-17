"""Live expired-link refresh check: re-resolve from the capture page, then
fetch only 3 MiB, pause and cancel. Never downloads the whole file."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import DownloadEngine

EXPIRED_URL = (
    "https://vcdn.porndd.com/remote_control.php?file="
    "lJnLXOgzcoqsxmvYGb4Xy90x_7cS6M7xTChOUR-KTfBZUB6vFBhpsD8tyqyiHp9"
    "I8cYiDuywtFEVRaomjc62xJ4CbFsjZfpk2xeVWdb3sXN2KPb1J3kWqUOXFIyxLZ5"
    "X8rkIG0kcCLkCNwpnamtGCETTPOxBR6vaaYM19TknpBweioSh78QZR56n-oA4"
    "PloIS0WMckwHv2EVe63W.mp4&acctoken="
    "MTU2MmM2NGQ3NjgzY2RlNDVlMTg0ZDM3NzAxNzU4YTNjMDExOTRmMzIyYjFkMWU2NGIwZDk0MWZkN2ZiYjI4NHwxNzk1MDU1OTk0fDE0NTUwMHxwb3JuZGQuY29tfDF8fGRkMDU5MmQ1ZDYwZDY2MDM3MDgwMWVhOWRkYjQ5ZGQw"
)
SOURCE_URL = (
    "https://porndd.com/video/11535/claudy-asmr-14-nov-2026-massage-you-need-"
    "this-olympian-tier/"
)


def main() -> int:
    url = os.environ.get("PYDM_EXPIRED_URL", EXPIRED_URL)
    source = os.environ.get("PYDM_SOURCE_URL", SOURCE_URL)
    tmp = tempfile.mkdtemp(prefix="mydm-refresh-")
    engine = DownloadEngine(os.path.join(tmp, "dl"), threads=4, max_concurrent=1,
                            state_path=os.path.join(tmp, "state.sqlite3"))
    task = engine.add(url, filename="claudy-asmr-refresh.mp4", source_url=source,
                      threads=4)
    passed = False
    try:
        deadline = time.time() + 60
        refreshed = False
        while time.time() < deadline:
            if task.url != url and not refreshed:
                refreshed = True
                print("REFRESHED new url:", task.url[:160])
            if task.status == "error":
                print("FAILED:", task.error_code, task.error)
                break
            if refreshed and task.status == "downloading" and \
                    task.downloaded >= 3 * 1024 * 1024:
                passed = True
                break
            time.sleep(0.1)
        if not passed:
            return 1
        print("STARTED  filename:", task.filename)
        print("         size    :", task.total_size, "ranges:", task.support_range)
        print("         fetched :", task.downloaded)
        task.pause()
        time.sleep(0.6)
        settled = task.downloaded
        time.sleep(1.0)
        stable = settled == task.downloaded
        print("PAUSED   status:", task.status, "stable:", stable)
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
