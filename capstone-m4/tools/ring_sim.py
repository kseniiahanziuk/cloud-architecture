"""Experiment behind ADR 0005: which hash function and how many virtual nodes.

Run:  python3 tools/ring_sim.py          (about 20 s on a laptop, standard library only)

It builds a consistent hashing ring the same way kvstore/ring.py does
(64-bit positions, "<shard>#<i>" labels for virtual nodes, bisect lookup) and
measures three things.

1. Hash speed, in keys per second, in this Python process.

2. Expected balance, from arc lengths. If keys hash uniformly, a shard's share
   of keys equals the share of the ring its virtual nodes cover. That share is
   computed exactly from the positions, without generating keys, for 40
   different sets of shard names ("trials"), because one ring layout is a
   single random sample. Reported: mean and worst (max) imbalance of the
   busiest shard above an even share, for 2 shards (M2) and 3 shards; and the
   share of the ring that moves when a third shard joins (ideal 1/3).

3. Real keys: 200,000 YCSB-style keys ("user" + number, prefixed with the
   table name as the router does) assigned to 2 shards with 128 vnodes, to
   check that the key hashes really are uniform. A hash that is fast but not
   uniform on sequential keys (crc32) fails here even if its ring looks fine.
"""
from __future__ import annotations

import bisect
import hashlib
import statistics
import time
import zlib

RING = 1 << 64


def h_blake2b(data: bytes) -> int:
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "big")


def h_md5(data: bytes) -> int:
    return int.from_bytes(hashlib.md5(data).digest()[:8], "big")


def h_sha1(data: bytes) -> int:
    return int.from_bytes(hashlib.sha1(data).digest()[:8], "big")


def h_crc32(data: bytes) -> int:
    # 32-bit hash scaled to the 64-bit ring so arcs are comparable.
    return zlib.crc32(data) << 32


HASHES = {"blake2b-64": h_blake2b, "md5-64": h_md5, "sha1-64": h_sha1, "crc32": h_crc32}
VNODES = [1, 8, 32, 64, 128, 256, 512]
TRIALS = 40


def build_ring(shards, vnodes, h):
    points = sorted((h(f"{s}#{i}".encode()), s) for s in shards for i in range(vnodes))
    return [p for p, _ in points], [s for _, s in points]


def arc_shares(ring, shards):
    """Share of the ring owned by each shard. A key belongs to the first vnode
    strictly clockwise (bisect_right), so the arc [previous position, position)
    is owned by the vnode at `position`; the wrap-around arc goes to the first vnode."""
    positions, owners = ring
    shares = {s: 0 for s in shards}
    prev = positions[-1] - RING
    for p, s in zip(positions, owners):
        shares[s] += p - prev
        prev = p
    return {s: v / RING for s, v in shares.items()}


def busiest_over_even(shares):
    return (max(shares.values()) * len(shares) - 1) * 100


def owner(ring, hashed_key):
    positions, owners = ring
    i = bisect.bisect_right(positions, hashed_key)
    return owners[0] if i == len(positions) else owners[i]


def main():
    keys = [f"usertable\x00user{n}".encode() for n in range(200_000)]

    print("1. Hash speed (single thread, this machine)")
    for name, h in HASHES.items():
        t0 = time.perf_counter()
        for k in keys:
            h(k)
        print(f"   {name:<11} {len(keys) / (time.perf_counter() - t0) / 1e6:5.2f} M keys/s")

    print(f"\n2. Expected balance from arc lengths, {TRIALS} trials with different shard names")
    print("   imbalance = busiest shard above an even share (0 % is perfect);")
    print("   moved = ring share taken over by a third shard (ideal 33.3 %)\n")
    hdr = f"   {'hash':<11}{'vnodes':>7}{'2 shards mean':>15}{'2 shards max':>14}{'3 shards mean':>15}{'3 shards max':>14}{'moved mean':>12}"
    print(hdr)
    print("   " + "-" * (len(hdr) - 3))
    for name, h in HASHES.items():
        for v in VNODES:
            imb2, imb3, moved = [], [], []
            for t in range(TRIALS):
                two = [f"shard-a-{t}", f"shard-b-{t}"]
                three = two + [f"shard-c-{t}"]
                s2 = arc_shares(build_ring(two, v, h), two)
                s3 = arc_shares(build_ring(three, v, h), three)
                imb2.append(busiest_over_even(s2))
                imb3.append(busiest_over_even(s3))
                moved.append(s3[three[2]] * 100)
            print(f"   {name:<11}{v:>7}{statistics.mean(imb2):>14.1f}%{max(imb2):>13.1f}%"
                  f"{statistics.mean(imb3):>14.1f}%{max(imb3):>13.1f}%{statistics.mean(moved):>11.1f}%")
        print()

    print("3. Real keys: 200,000 YCSB keys, 2 shards, 128 vnodes, shard names shard-a / shard-b")
    for name, h in HASHES.items():
        ring = build_ring(["shard-a", "shard-b"], 128, h)
        expected = arc_shares(ring, ["shard-a", "shard-b"])["shard-a"]
        got = sum(1 for k in keys if owner(ring, h(k)) == "shard-a") / len(keys)
        print(f"   {name:<11} shard-a ring share {expected * 100:5.1f}%, keys actually on shard-a {got * 100:5.1f}%")

    print("\nLookup cost: bisect over 2 x 128 = 256 positions is 8 comparisons, so the")
    print("vnode count has no visible effect on request latency at this scale.")


if __name__ == "__main__":
    main()
