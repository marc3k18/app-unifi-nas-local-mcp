#!/usr/bin/env python3
"""Quick smoke test of the MCP server (reads only, plus the plan of a write that is NOT sent).
Usage: python test_server.py [URL] [NAS]   (defaults: http://127.0.0.1:8790/mcp and the first NAS)"""
import json
import sys
import urllib.request

URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8790/mcp"


def call(method, params=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode()
    req = urllib.request.Request(URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def tool(name, **args):
    r = call("tools/call", {"name": name, "arguments": args})
    return "".join(c.get("text", "") for c in r["result"]["content"])


tools = [t["name"] for t in call("tools/list")["result"]["tools"]]
print(len(tools), "tools:", ", ".join(tools))
print(tool("list_nas")[:800])
nas = sys.argv[2] if len(sys.argv) > 2 else json.loads(tool("list_nas"))[0]["nas"]
for t in ("nas_summary", "list_backup_tasks", "list_backup_accounts", "snapshots"):
    print(f"--- {t}"); print(tool(t, nas=nas)[:1200])
print("--- list_endpoints remote-backup task"); print(tool("list_endpoints", filter="remote-backup task")[:600])
print("--- plan only (nothing sent)"); print(tool("start_backup_task", nas=nas, task_id="example"))
