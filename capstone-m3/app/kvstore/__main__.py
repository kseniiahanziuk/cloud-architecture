"""Entry point:

  python3 -m kvstore coordinator --mode sharded --port 8080 --state-dir /var/lib/kvstore
  python3 -m kvstore shard --shard-id shard-a --replica-id shard-a-1 --role leader \
      --data-dir /var/lib/kvstore --port 8081 \
      --advertise-url http://10.20.10.37:8081 --coordinator-url http://10.20.10.5:8080
  python3 -m kvstore shard --shard-id shard-a --replica-id shard-a-2 --role follower \
      --leader-url http://10.20.10.37:8081 --data-dir /var/lib/kvstore --port 8081 ...

Every option can also come from an environment variable (KV_<OPTION>).
On AWS the systemd unit written by deploy/install.sh passes them as arguments.
N, W and R (--replication-factor, --write-quorum, --read-quorum) are checked
at start on every node: 1 <= W, R <= N and R + W > N (ADR 0009).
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
from .replica import QuorumSettings, ReplicaNode
from .replog import LogCorrupted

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
        sp.add_argument("--replication-factor", type=int, default=int(env("replication_factor", 3)), help="N")
        sp.add_argument("--write-quorum", type=int, default=int(env("write_quorum", 2)), help="W")
        sp.add_argument("--read-quorum", type=int, default=int(env("read_quorum", 2)), help="R")
        sp.add_argument("--allow-weak-quorum", action="store_true", default=env("allow_weak_quorum") == "1",
                        help="allow R + W <= N (stale reads possible); for experiments only")

    c = sub.add_parser("coordinator")
    common(c, 8080)
    c.add_argument("--mode", choices=MODES, default=env("mode", "single"))
    c.add_argument("--vnodes", type=int, default=int(env("vnodes", 128)))
    c.add_argument("--state-dir", default=env("state_dir"), help="where the table catalog is kept")
    c.add_argument("--hedge-ms", type=float, default=float(env("hedge_ms", 50)),
                   help="ask one more replica if a quorum read has not got R answers after this long")

    s = sub.add_parser("shard", help="one replica of a shard")
    common(s, 8081)
    s.add_argument("--shard-id", default=env("shard_id"), required=env("shard_id") is None)
    s.add_argument("--replica-id", default=env("replica_id"), help="<shard-id>-<n>; default <shard-id>-1")
    s.add_argument("--role", choices=("leader", "follower"), default=env("replica_role", "leader"))
    s.add_argument("--leader-url", default=env("leader_url"), help="followers: the leader's internal URL")
    s.add_argument("--data-dir", default=env("data_dir"), required=env("data_dir") is None,
                   help="directory of replication.log")
    s.add_argument("--advertise-url", default=env("advertise_url"),
                   help="URL the coordinator and followers use to reach this replica (default http://127.0.0.1:<port>)")
    s.add_argument("--coordinator-url", default=env("coordinator_url"))
    s.add_argument("--ack-timeout", type=float, default=float(env("ack_timeout", 1.0)),
                   help="leader: how long a write waits for W-1 followers before answering 503")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = QuorumSettings(args.replication_factor, args.write_quorum, args.read_quorum,
                                  args.allow_weak_quorum)
    except ValueError as e:
        log.error("refusing to start: %s", e)
        return 2
    if settings.weak:
        log.warning("R + W <= N (N=%d W=%d R=%d): reads may miss confirmed writes", settings.n, settings.w, settings.r)

    if args.role == "coordinator":
        app = Coordinator(args.mode, args.vnodes, args.state_dir, args.version, args.heartbeat_seconds,
                          settings=settings, hedge_delay=args.hedge_ms / 1000.0)
        log.info("coordinator %s mode=%s vnodes=%d port=%d N=%d W=%d R=%d", args.version, args.mode,
                 args.vnodes, args.port, settings.n, settings.w, settings.r)
    else:
        advertise = args.advertise_url or f"http://127.0.0.1:{args.port}"
        replica_id = args.replica_id or f"{args.shard_id}-1"
        try:
            app = ReplicaNode(args.shard_id, replica_id, args.role, args.data_dir, advertise,
                              args.coordinator_url, args.leader_url, settings, args.version,
                              args.heartbeat_seconds, args.ack_timeout)
        except (ValueError, LogCorrupted) as e:
            log.error("refusing to start: %s", e)
            return 2
        log.info("replica %s (%s of %s) version %s port=%d advertise=%s leader=%s coordinator=%s, "
                 "log at version %d", replica_id, args.role, args.shard_id, args.version, args.port, advertise,
                 args.leader_url or "-", args.coordinator_url, app.log.last_version)
        if not args.coordinator_url:
            log.warning("no --coordinator-url: this replica will not register itself")

    server = serve(args.host, args.port, app.router, args.access_log)

    def stop(signum, frame):
        log.info("signal %d, shutting down", signum)
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if isinstance(app, ReplicaNode):
        app.start()
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        if isinstance(app, ReplicaNode):
            app.stop()
        server.close_connections()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
