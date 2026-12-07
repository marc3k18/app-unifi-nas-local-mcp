# Unifi-NAS-Local-MCP

An [MCP](https://modelcontextprotocol.io) server to manage one or more UniFi NAS devices (UNAS 2, UNAS 4, UNAS Pro...) on your local network from an assistant such as Claude.

It talks directly to each NAS through the internal **UniFi Drive** API: disk health, storage pools, shared drives, snapshots and, above all, **backup tasks** (list, check, start, stop, create, update, delete).

> **Disclaimer.** Ubiquiti does not publish an official API for UniFi Drive. This project uses the internal API that the NAS web interface relies on. It is undocumented and may change with any Drive update. This project is not affiliated with or endorsed by Ubiquiti. UniFi is a trademark of Ubiquiti Inc.

Tested with a UNAS 2 running UniFi OS 6.0 and UniFi Drive 4.6.4.

## Tools

| Tool | Purpose |
|---|---|
| `list_nas` | configured NAS devices, model, reachable or not |
| `nas_summary` | pools, disks (state, temperature, bad sectors), shared drives, snapshots, backup tasks |
| `storage` | full storage details (RAID, disks, cache, scrubbing) |
| `shared_drives` | shared drives |
| `snapshots` | snapshot schedules and state |
| `list_backup_tasks`, `get_backup_task` | remote backup tasks and their last run |
| `list_backup_accounts` | destination accounts (S3, B2, Wasabi, Google Drive, OneDrive, Dropbox, UniFi Cloud Storage, another UNAS) |
| `check_backup_task` | tests a task's connection to its destination |
| `start_backup_task`, `stop_backup_task` | start or stop a backup |
| `create_backup_task`, `update_backup_task`, `delete_backup_task` | task management (creation is experimental) |
| `list_endpoints` | catalog of the 260 known Drive API paths |
| `raw_request` | any API path |

**Guarded writes.** Every action that changes the NAS first returns a *plan* and sends nothing. It only runs with `confirm=true`, after the user approves, and it is written to the audit log.

Passwords, keys and tokens are redacted in responses, and so are the names and emails of UniFi accounts (set `UNAS_SHOW_PERSONAL=true` to show them).

## Installation

### Prerequisites

- Python 3.11 or newer
- A machine on the same network as your NAS devices (the server calls each NAS directly over HTTPS)
- A local UniFi OS account on each NAS (see [NAS account](#nas-account) below)

### Steps

```bash
git clone https://github.com/marc3k18/app-unifi-nas-local-mcp.git
cd app-unifi-nas-local-mcp
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp .env.example .env      # then fill in your NAS devices
set -a; . ./.env; set +a
venv/bin/python server.py
```

The server listens with streamable HTTP on `http://<host>:8790/mcp`.

Quick test (reads only; a write tool is called without `confirm`, so only its plan is returned). Run it in a second terminal while the server is running, with one of the names from `UNAS_DEVICES`:

```bash
venv/bin/python test_server.py http://127.0.0.1:8790/mcp MY-NAS
```

On Windows, use `venv\Scripts\python` instead of `venv/bin/python` and set the variables from `.env` in your shell or service manager.

### Connect an MCP client

The server speaks streamable HTTP, so any MCP client that supports HTTP servers can use it. For example, with Claude Code:

```bash
claude mcp add --transport http unifi-nas http://127.0.0.1:8790/mcp
```

For clients that only launch stdio servers, put an HTTP-to-stdio bridge such as [`mcp-remote`](https://www.npmjs.com/package/mcp-remote) in between:

```json
{
  "mcpServers": {
    "unifi-nas": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "http://127.0.0.1:8790/mcp"]
    }
  }
}
```

If the client runs on another machine, set `MCP_HOST=0.0.0.0` and add the host and port it will use (for example `nas-mcp.lan:8790`) to `MCP_ALLOWED_HOSTS`, then read the [Security](#security) section.

### NAS account

Use a **local UniFi OS account** (not a UI cloud account with two-factor authentication) with the Drive administrator role. A dedicated account is best.

### systemd service (example)

Save as `/etc/systemd/system/unifi-nas-local-mcp.service`, then run `sudo systemctl daemon-reload && sudo systemctl enable --now unifi-nas-local-mcp`.

```ini
[Unit]
Description=UniFi NAS local MCP server
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/opt/unifi-nas-local-mcp
EnvironmentFile=/opt/unifi-nas-local-mcp/.env
ExecStart=/opt/unifi-nas-local-mcp/venv/bin/python server.py
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## Security

- The server has no authentication of its own: only open its port to the local machine and your MCP gateway (firewall).
- DNS rebinding protection only accepts the hosts listed in `MCP_ALLOWED_HOSTS`.
- Keep `.env` out of git (already in `.gitignore`).

## How the API was found

The paths come from the UniFi Drive web interface (the JavaScript served by the NAS) and were then checked read-only against a real NAS. No code from another project is reused.

## License

MIT, see [LICENSE](LICENSE).
