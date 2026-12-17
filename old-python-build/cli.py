"""Headless CLI / daemon for MyDM.

Examples:
    python cli.py daemon
    python cli.py add https://example.com/file.zip --threads 12 --queue Nightly
    python cli.py list
    python cli.py pause <id>
    python cli.py speed <id> 1048576
    python cli.py refresh <id> https://cdn.example.com/new-signed-url
    python cli.py global-speed 2097152
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.ipc import IPCServer
from core import DownloadEngine
from core.utils import APPDATA_DIR, format_size, format_speed


def base_url(args) -> str:
    return f"http://127.0.0.1:{args.port}"


def request(args, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        base_url(args) + path, data=data,
        headers={"Content-Type": "application/json"} if data else {},
    )
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read().decode("utf-8"))


def cmd_daemon(args) -> int:
    config_path = os.path.join(APPDATA_DIR, "config.json")
    config = {}
    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            config = json.load(fh)
    except Exception:
        pass
    engine = DownloadEngine(
        dest_dir=args.dir or config.get("download_dir") or os.path.join(os.path.expanduser("~"), "Downloads", "MyDM"),
        threads=args.threads or config.get("threads") or 8,
        max_concurrent=args.max_concurrent or config.get("max_concurrent") or 3,
        global_speed_limit=args.speed or 0,
        queue_limits={"Nightly": args.max_concurrent or 2},
    )
    ipc = IPCServer(engine, port=args.port)
    if not ipc.start():
        print(f"Port {args.port} is already in use.", file=sys.stderr)
        return 1
    print(f"MyDM daemon listening at {ipc.address}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down…")
        ipc.stop()
        engine.shutdown()
    return 0


def cmd_add(args) -> int:
    result = request(args, "/enqueue", {
        "url": args.url, "filename": args.filename, "threads": args.threads,
        "queue": args.queue, "speed_limit": args.speed, "category": args.category,
        "media": args.media, "referer": args.referer,
        "source_url": args.source or args.referer,
    })
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def cmd_list(args) -> int:
    status = request(args, "/status")
    tasks = status["tasks"]
    if not tasks:
        print("No downloads.")
        return 0
    print(f"{'ID':<10} {'STATUS':<12} {'PROGRESS':>8} {'SIZE':>12}  NAME")
    for task in tasks:
        pct = int(task["progress"] * 100)
        print(f"{task['id'][:10]:<10} {task['status']:<12} {pct:>7}% "
              f"{format_size(task['size']):>12}  {task['filename']}")
    print(f"\nQueues: {status.get('queues')}")
    print(f"Global limit: {format_speed(status.get('global_speed', 0))}")
    return 0


def _control(args, action: str, extra: dict | None = None) -> int:
    payload = {"id": args.id, "action": action}
    payload.update(extra or {})
    result = request(args, "/control", payload)
    print(json.dumps(result))
    return 0 if result.get("ok") else 1


def cmd_global_speed(args) -> int:
    request(args, "/global-speed", {"rate": args.rate})
    print(json.dumps({"ok": True}))
    return 0


def cmd_queue(args) -> int:
    print(json.dumps(request(args, "/queues", {"name": args.name, "limit": args.limit})))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="mydm", description="MyDM CLI")
    parser.add_argument("--port", type=int, default=20260, help="IPC port")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("daemon", help="run a headless download daemon")
    p.add_argument("--dir", help="download directory")
    p.add_argument("--threads", type=int)
    p.add_argument("--max-concurrent", type=int, dest="max_concurrent")
    p.add_argument("--speed", type=float, help="global speed limit in bytes/s")
    p.set_defaults(func=cmd_daemon)

    p = sub.add_parser("add", help="enqueue a URL")
    p.add_argument("url")
    p.add_argument("--filename")
    p.add_argument("--threads", type=int)
    p.add_argument("--queue", default="Default")
    p.add_argument("--speed", type=float, default=0)
    p.add_argument("--category", default="General")
    p.add_argument("--media", action="store_true", help="force HLS/DASH handling")
    p.add_argument("--referer", help="Referer for hotlink-protected CDNs")
    p.add_argument("--source", help="capture page URL used to refresh expired links")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list downloads")
    p.set_defaults(func=cmd_list)

    for name, action in (("pause", "pause"), ("resume", "resume"),
                         ("cancel", "cancel"), ("remove", "remove")):
        p = sub.add_parser(name, help=f"{name} a download")
        p.add_argument("id")
        p.set_defaults(func=lambda a, act=action: _control(a, act))

    p = sub.add_parser("speed", help="set per-download speed limit")
    p.add_argument("id")
    p.add_argument("rate", type=float, help="bytes per second (0 = unlimited)")
    p.set_defaults(func=lambda a: _control(a, "speed", {"rate": a.rate}))

    p = sub.add_parser("refresh", help="update a signed/expiring URL")
    p.add_argument("id")
    p.add_argument("url")
    p.set_defaults(func=lambda a: _control(a, "refresh_url", {"url": a.url}))

    p = sub.add_parser("refresh-link", help="re-resolve an expired link from its capture page")
    p.add_argument("id")
    p.set_defaults(func=lambda a: _control(a, "refresh"))

    p = sub.add_parser("global-speed", help="set the global speed limit")
    p.add_argument("rate", type=float)
    p.set_defaults(func=cmd_global_speed)

    p = sub.add_parser("queue", help="create or update a queue")
    p.add_argument("name")
    p.add_argument("limit", type=int)
    p.set_defaults(func=cmd_queue)

    args = parser.parse_args()
    try:
        return int(args.func(args) or 0)
    except (urllib.error.URLError, ConnectionRefusedError):
        print(f"Cannot reach the daemon at {base_url(args)}. Is it running?", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
