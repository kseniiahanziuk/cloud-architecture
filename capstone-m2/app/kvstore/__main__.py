"""Entry point:

  python3 -m kvstore coordinator --mode sharded --port 8080 --state-dir /var/lib/kvstore
  python3 -m kvstore shard --shard-id shard-a --port 8081 \
      --advertise-url http://10.20.10.37:8081 --coordinator-url http://10.20.10.5:8080

Every option can also come from an environment variable (KV_<OPTION>).
On AWS the systemd unit written by deploy/install.sh passes them as arguments.
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading

from .coordinator import MODES, Coordinator
from .httpserver import serve
from .shard import ShardNode

log = logging.getLogger("kvstore")


def env(name: str, default=None):
    return os.environ.get("KV_" + name.upper(), default)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kvstore")
    sub = p.add_subparsers(dest="role", required=True)

    def common(sp: argparse.ArgumentParser, port: int) -> None:
        sp.add_argument("--host", default=env("host", "0.0.0.0"))
        sp.add_argument("--port", type=int, default=int(env("port", port)))
        sp.add_argument("--version", default=env("version", "dev"), help="build version shown in /health")
        sp.add_argument("--heartbeat-seconds", type=float, default=float(env("heartbeat_seconds", 5)))
        sp.add_argument("--access-log", action="store_true", default=env("access_log") == "1")
        sp.add_argument("--log-level", default=env("log_level", "INFO"))

    c = sub.add_parser("coordinator")
    common(c, 8080)
    c.add_argument("--mode", choices=MODES, default=env("mode", "single"))
    c.add_argument("--vnodes", type=int, default=int(env("vnodes", 128)))
    c.add_argument("--state-dir", default=env("state_dir"), help="where the table catalog is kept")

    s = sub.add_parser("shard")
    common(s, 8081)
    s.add_argument("--shard-id", default=env("shard_id"), required=env("shard_id") is None)
    s.add_argument("--advertise-url", default=env("advertise_url"),
                   help="URL the coordinator uses to reach this shard (default http://127.0.0.1:<port>)")
    s.add_argument("--coordinator-url", default=env("coordinator_url"))
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    if args.role == "coordinator":
        app = Coordinator(args.mode, args.vnodes, args.state_dir, args.version, args.heartbeat_seconds)
        router = app.router
        log.info("coordinator %s mode=%s vnodes=%d port=%d", args.version, args.mode, args.vnodes, args.port)
    else:
        advertise = args.advertise_url or f"http://127.0.0.1:{args.port}"
        app = ShardNode(args.shard_id, advertise, args.coordinator_url, args.version, args.heartbeat_seconds)
        router = app.router
        log.info("shard %s version %s port=%d advertise=%s coordinator=%s",
                 args.shard_id, args.version, args.port, advertise, args.coordinator_url)
        if not args.coordinator_url:
            log.warning("no --coordinator-url: this shard will not register itself")

    server = serve(args.host, args.port, router, args.access_log)

    def stop(signum, frame):
        log.info("signal %d, shutting down", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if isinstance(app, ShardNode):
        app.start_heartbeat()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.close_connections()
        server.server_close()
        if isinstance(app, ShardNode):
            app.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
