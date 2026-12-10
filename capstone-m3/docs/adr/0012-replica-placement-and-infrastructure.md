# ADR 0012: Replica placement and infrastructure

## Context

Six replicas (two shards, N = 3, ADR 0009) have to run somewhere in the Learner Lab next to the coordinator and the bench host, with their logs on disk (ADR 0011). Limits and facts that decide the layout:

- At most 9 instances in the lab, stopped ones included, and 32 vCPUs (`capstone-m1/quotas_and_budget.md`).
- The M1 network has two private subnets, in us-east-1a and us-east-1b; the third AZ is not used (M1 open item).
- An instance replaced by CloudFormation loses its root volume (`DeleteOnTermination: true`), and with it a replica's log.
- Learner Lab stops instances at the end of a session; volumes and private IPs survive a stop.
- The M2 stack `capstone-app` (4 instances) exists, and M2's `deploy.sh` and pipeline deploy to it.

## Options considered

**How many instances**

- *One instance per replica (6 replicas + coordinator + bench host = 8).* Every replica fails independently, which is what replication is for.
- *Several replicas per instance (e.g. three processes on two instances).* Fewer instances, but a failed instance takes several replicas of the same shard with it, and the failure tests would test processes, not machines.
- *Drop the bench host (7 instances).* It is the only way into the VPC (Session Manager) and the YCSB client, which M2 established must not share a node with the store.

**Placement across AZs**

- *All replicas of a shard in one subnet.* Losing that AZ loses the shard.
- *Replicas of each shard in both subnets, leaders in different AZs.* Losing one AZ leaves every shard with at least one replica, and one AZ never holds both leaders. With two AZs and three replicas, one AZ always has two replicas of a shard, so an AZ outage can still take a write quorum away from one shard.
- *A third AZ.* Would allow one replica per AZ but needs two more subnets in the network stack, an M1 change that is not needed for the M3 requirements.

**Where the log is stored**

- *The root volume (8 GiB gp3), `/var/lib/kvstore`.* No extra resources; survives reboot and stop/start.
- *A separate EBS volume per replica with `DeletionPolicy: Retain`.* Would survive a replacement of the instance, but adds six volumes and attachment logic, and retained volumes keep costing after the stack is gone.
- *Instance store.* Not available on `t3`.

**Getting from M2 to M3**

- *Update the M2 stack in place.* The launch template's user data changes (new tags to read), so every instance is replaced; CloudFormation creates the new ones before deleting the old, 4 + 8 = 12 > 9.
- *Delete the M2 stack, then create the M3 one.* M2 data is in memory and lost on any restart anyway.

## Decision

- **8 instances**: coordinator, `shard-a-1` … `shard-b-3`, bench host; all `t3.micro` except the bench host (`t3.small`), as in M2.
- **Placement**: private A (us-east-1a): coordinator, shard-a-1 (leader), shard-a-3, shard-b-2. Private B (us-east-1b): shard-a-2, shard-b-1 (leader), shard-b-3.
- **Log on the root volume**, `/var/lib/kvstore` (systemd `StateDirectory`), 8 GiB gp3 as in M2.
- **Replication traffic**: a new ingress rule, port 8081 from the replica security group to itself. Replicas still accept nothing from the bench host.
- **Roles and wiring from tags**: `KvShardId`, `KvReplicaId`, `KvReplicaRole`, `KvLeaderUrl` (the leader's private IP, which survives stop/start), `KvReplicationFactor`, `KvWriteQuorum`, `KvReadQuorum`. The bootstrap script in the launch template reads them on every boot.
- **Milestone guard**: the stack outputs `Milestone: m3`; `deploy.sh` refuses to update a `capstone-app` stack without it and prints the commands to delete the M2 stack first.
- The pipeline moves to `m3-pipeline.yml`; `m2-pipeline.yml` keeps its test job and no longer deploys, because both would deploy `capstone-app`.

## Consequences

- One instance of headroom. A template change that replaces nodes cannot run in place and would delete their logs; every template change is previewed with a change set (`Replacement: True` must not appear on a replica), as in M2.
- About $0.094 per lab hour for the instances (7 × $0.0104 + about $0.021, on-demand us-east-1), plus 64 GiB of gp3 for as long as the stack exists: $0.08 per GB-month in us-east-1 (checked 2026-12-10), about $5.10 a month.
- An AZ outage in us-east-1b (shard-a-2, shard-b-1, shard-b-3) leaves shard-a with its leader and shard-a-3, so shard-a keeps reads and writes; shard-b keeps only shard-b-2, so it loses both. An outage in us-east-1a takes the coordinator with it, and with a single coordinator the whole store is unreachable, although shard-b would still have its leader and a follower. So the single point of failure is the coordinator's AZ, not a replica placement. A third pair of subnets (one replica of each shard per AZ) and more than one coordinator are the fixes, noted for M4 and M5. (Corrected after the AI critique, point R4: the first version of this paragraph had shard-a losing its quorum in a us-east-1b outage.)
- Stopping instances in the console is the way to simulate failures in the checks; it keeps the volume, so a stopped replica comes back with its log.

## Where it lives

- `capstone-m3/iac/app.yaml` (instances, tags, `ShardFromShards`, `Milestone` output)
- `capstone-m3/deploy/install.sh` (replica arguments, data directory)
- `capstone-m3/scripts/deploy.sh` (milestone guard), `.github/workflows/m3-pipeline.yml`

## To verify

- EC2 console after the first deploy: 8 instances, placement as above, only the bench host with a public IP.
- New lab session: all 8 instances running again, every replica's `last_version` unchanged.
