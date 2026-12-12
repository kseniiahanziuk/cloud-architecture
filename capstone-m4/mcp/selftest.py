#!/usr/bin/env python3
"""Drive kvstore_mcp.py the way an MCP client does, and check the answers.

  KV_MCP_URL=http://127.0.0.1:8090 KV_MCP_AGENT_KEY=... python3 mcp/selftest.py
  on the bench host:  python3 /opt/kvstore/current/mcp/selftest.py --url http://127.0.0.1:8090 --key "$KEY"

Starts the server as a child process (stdio), sends initialize,
notifications/initialized, tools/list and a sequence of tool calls, prints
every request and answer (the transcript is the evidence), and exits 1 if an
answer is not what the agent boundaries (ADR 0015) say it must be:

  create -> exists -> read -> create again (ITEM_EXISTS) -> a table that is not
  allowed (TABLE_NOT_ALLOWED) -> delete -> exists (false) -> a wrong key (401).

The table (default agent_notes) must exist; --create-table registers it with an
ordinary (non-agent) request to the coordinator first, since agents cannot.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))


class Client:
    def __init__(self, env: Dict[str, str]) -> None:
        self.p = subprocess.Popen([sys.executable, os.path.join(HERE, "kvstore_mcp.py")], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=sys.stderr, text=True, env=env, bufsize=1)
        self.next_id = 1

    def send(self, method: str, params: Any = None, notify: bool = False) -> Any:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            msg["id"] = self.next_id
            self.next_id += 1
        line = json.dumps(msg)
        print(">>", line)
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        answer = self.p.stdout.readline()
        print("<<", answer.rstrip())
        return json.loads(answer)

    def close(self) -> None:
        self.p.stdin.close()
        self.p.wait(timeout=5)


def tool(c: Client, name: str, **args: Any) -> Dict[str, Any]:
    r = c.send("tools/call", {"name": name, "arguments": args})
    return r["result"]


def main(argv: List[str] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("KV_MCP_URL", "http://127.0.0.1:8090"))
    ap.add_argument("--key", default=os.environ.get("KV_MCP_AGENT_KEY", ""))
    ap.add_argument("--table", default="agent_notes")
    ap.add_argument("--forbidden-table", default="demo")
    ap.add_argument("--create-table", metavar="COORDINATOR_URL",
                    help="register --table first with a normal request to this coordinator URL")
    a = ap.parse_args(argv)
    if a.create_table:
        req = urllib.request.Request(a.create_table.rstrip("/") + "/tables", method="POST",
                                     data=json.dumps({"name": a.table, "partition_key": {"name": "note_id",
                                                                                          "type": "S"}}).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
            print(f"table {a.table} registered")
        except urllib.error.HTTPError as e:
            print(f"table {a.table}: HTTP {e.code} (409 = already there)")
    env = dict(os.environ, KV_MCP_URL=a.url, KV_MCP_AGENT_KEY=a.key)
    env.pop("KV_MCP_TABLES", None)          # let the store, not the MCP server, refuse other tables
    failures: List[str] = []

    def expect(cond: bool, what: str) -> None:
        print(("   ok   " if cond else "   FAIL ") + what)
        if not cond:
            failures.append(what)

    c = Client(env)
    init = c.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "selftest", "version": "1"}})
    expect(init["result"]["serverInfo"]["name"] == "capstone-kvstore", "initialize answers with serverInfo")
    c.send("notifications/initialized", notify=True)
    names = [t["name"] for t in c.send("tools/list")["result"]["tools"]]
    expect(sorted(names) == ["create_record", "delete_record", "exists_record", "read_record"],
           f"exactly four tools: {names}")
    note = "n-" + time.strftime("%H%M%S")
    r = tool(c, "create_record", table=a.table, pk=note, attributes={"text": "hello from selftest"})
    expect(not r["isError"] and r["structuredContent"].get("created"), "create_record creates")
    r = tool(c, "exists_record", table=a.table, pk=note)
    expect(r["structuredContent"].get("exists") is True, "exists_record finds it")
    r = tool(c, "read_record", table=a.table, pk=note)
    expect(r["structuredContent"].get("attributes", {}).get("text") == "hello from selftest", "read_record reads it")
    r = tool(c, "create_record", table=a.table, pk=note, attributes={"text": "overwrite?"})
    expect(r["isError"] and r["structuredContent"].get("error") == "ITEM_EXISTS", "create never overwrites")
    r = tool(c, "read_record", table=a.forbidden_table, pk="k000")
    expect(r["isError"] and r["structuredContent"].get("error") == "TABLE_NOT_ALLOWED",
           f"table {a.forbidden_table} refused by the store")
    r = tool(c, "delete_record", table=a.table, pk=note)
    expect(r["structuredContent"].get("deleted") is True, "delete_record deletes")
    r = tool(c, "exists_record", table=a.table, pk=note)
    expect(r["structuredContent"].get("exists") is False, "gone after delete")
    r = c.send("tools/call", {"name": "update_record", "arguments": {}})
    expect("error" in r, "no update tool (unknown tool is a protocol error)")
    c.close()

    bad = Client(dict(env, KV_MCP_AGENT_KEY="wrong-key"))
    bad.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "selftest", "version": "1"}})
    r = tool(bad, "read_record", table=a.table, pk=note)
    expect(r["isError"] and r["structuredContent"].get("http_status") == 401, "a wrong key gets 401")
    bad.close()
    print("\nresult:", "all checks passed" if not failures else f"{len(failures)} failed: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
