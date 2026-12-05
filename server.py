#!/usr/bin/env python3
"""Unifi-NAS-Local-MCP: MCP server for one or more UniFi NAS (UNAS) devices on the local network.

Talks to the internal UniFi Drive API, the same one the NAS web interface uses.
This API is neither public nor documented by Ubiquiti and may change with any Drive update.

Configuration comes from environment variables only (see .env.example). No secrets in the code.
"""
import functools
import http.cookiejar
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

VERSION = "0.1.1"
HERE = Path(__file__).resolve().parent
PORT = int(os.environ.get("MCP_PORT", "8790"))
LISTEN_HOST = os.environ.get("MCP_HOST", "127.0.0.1")
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", f"127.0.0.1:{PORT},localhost:{PORT}").split(",") if h.strip()]
AUDIT_LOG = Path(os.environ.get("MCP_AUDIT_LOG", str(HERE / "logs" / "actions.log")))
VERIFY_TLS = os.environ.get("UNAS_VERIFY_TLS", "false").lower() in ("1", "true", "yes")
TIMEOUT = int(os.environ.get("UNAS_TIMEOUT", "15"))
MAX_OUTPUT = 40_000
DRIVE = "/proxy/drive"

SECRET_KEYS = re.compile(r"(pass|secret|token|apikey|api_key|accesskey|access_key|applicationkey|credential|privatekey|refresh)", re.I)
# Personal data of UniFi accounts (createdBy, owner...): hidden unless UNAS_SHOW_PERSONAL=true
PERSONAL_KEYS = re.compile(r"^(email|firstname|lastname|fullname|full_name|first_name|last_name|avatar|username|phone)$", re.I)
SHOW_PERSONAL = os.environ.get("UNAS_SHOW_PERSONAL", "false").lower() in ("1", "true", "yes")


def _env_key(name):
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


def _audit(entry):
    entry["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def redact(o):
    """Replace the value of sensitive fields (passwords, keys, tokens, personal data of accounts) with ***."""
    if isinstance(o, dict):
        def hide(k, v):
            if not isinstance(v, (str, int)) or isinstance(v, bool) or v in ("", None):
                return False
            return bool(SECRET_KEYS.search(k)) or (not SHOW_PERSONAL and bool(PERSONAL_KEYS.match(k)))
        return {k: ("***" if hide(k, v) else redact(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [redact(x) for x in o]
    return o


def output(o):
    t = o if isinstance(o, str) else json.dumps(redact(o), ensure_ascii=False, indent=1)
    return t if len(t) <= MAX_OUTPUT else t[:MAX_OUTPUT] + f"\n[... {len(t) - MAX_OUTPUT} characters truncated]"


class NASError(Exception):
    pass


class NAS:
    """Session on a UNAS: UniFi OS login (TOKEN cookie + CSRF token), automatic re-login."""

    def __init__(self, name, url, username, password):
        self.name, self.url, self.username, self._password = name, url.rstrip("/"), username, password
        self._lock = threading.Lock()
        self._csrf = None
        self._logged_in = False
        ctx = ssl.create_default_context()
        if not VERIFY_TLS:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        self._cookies = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookies),
                                                   urllib.request.HTTPSHandler(context=ctx))

    def _raw(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self._csrf and method != "GET":
            req.add_header("X-CSRF-Token", self._csrf)
        try:
            with self._opener.open(req, timeout=TIMEOUT) as r:
                code, headers, text = r.status, r.headers, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            code, headers, text = e.code, e.headers, e.read().decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise NASError(f"{self.name} unreachable ({self.url}): {e}")
        new_csrf = (headers.get("X-Updated-CSRF-Token") or headers.get("X-CSRF-Token")) if headers else None
        if new_csrf:
            self._csrf = new_csrf
        try:
            parsed = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = text[:2000]
        return code, parsed

    def login(self):
        self._cookies.clear()
        self._csrf = None
        code, _ = self._raw("POST", "/api/auth/login", {"username": self.username, "password": self._password, "rememberMe": False})
        if code != 200:
            raise NASError(f"{self.name}: login refused (HTTP {code}). Check the username and password.")
        self._logged_in = True

    def request(self, method, path, body=None):
        with self._lock:
            if not self._logged_in:
                self.login()
            code, data = self._raw(method, path, body)
            if code in (401, 403):
                self.login()
                code, data = self._raw(method, path, body)
            return code, data

    def drive(self, method, path, body=None):
        return self.request(method, DRIVE + path, body)


def _load_devices():
    names = [n.strip() for n in os.environ.get("UNAS_DEVICES", "").split(",") if n.strip()]
    devices = {}
    for name in names:
        k = _env_key(name)
        url, user, pwd = (os.environ.get(f"UNAS_{k}_{s}") for s in ("URL", "USERNAME", "PASSWORD"))
        if url and user and pwd:
            devices[name.lower()] = NAS(name, url, user, pwd)
    return devices


DEVICES = _load_devices()


def _nas(name):
    n = DEVICES.get((name or "").lower())
    if not n:
        raise NASError(f"Unknown NAS: {name!r}. Configured: {', '.join(x.name for x in DEVICES.values()) or 'none'}.")
    return n


def _data(code, data):
    if code >= 400:
        detail = data[:1500] if isinstance(data, str) else json.dumps(data, ensure_ascii=False)[:1500]
        raise NASError(f"HTTP {code}: {detail}")
    if isinstance(data, dict) and "data" in data and "err" in data:
        return data["data"]
    return data


def _get(name, path):
    return _data(*_nas(name).drive("GET", path))


def _write(name, method, path, body, confirm, action):
    """Write: without confirm=True, only returns the PLAN. With it, sends the request and logs it."""
    n = _nas(name)
    full = path if path.startswith("/proxy/") else DRIVE + path
    plan = {"nas": n.name, "action": action, "method": method, "path": full, "body": redact(body) if body is not None else None}
    if not confirm:
        return output({"PLAN (nothing was sent)": plan, "to execute": "call again with confirm=true, only after the user approves"})
    code, data = n.request(method, full, body)
    _audit({"nas": n.name, "action": action, "method": method, "path": full, "body": redact(body), "http": code})
    return output({"http": code, "response": data})


def _tool(f):
    """Return errors as readable text instead of an MCP exception."""
    @functools.wraps(f)
    def wrapper(*a, **k):
        try:
            return f(*a, **k)
        except NASError as e:
            return f"ERROR: {e}"
    return wrapper


mcp = MCPServer(
    "unifi-nas-local",
    instructions=(
        "Local management of UniFi NAS (UNAS) devices through the internal UniFi Drive API (unofficial). "
        "Start with list_nas. Reads are free. Every write (start_, stop_, create_, update_, delete_ tools, raw_request other than GET) "
        "first returns a PLAN: show it to the user and wait for approval before calling again with confirm=true. "
        "Passwords, keys, tokens and personal data of accounts (names, emails) are redacted in responses."
    ),
)


@mcp.tool()
@_tool
def list_nas() -> str:
    """List the configured NAS devices with model, Drive console name and whether they are reachable."""
    res = []
    for n in DEVICES.values():
        row = {"nas": n.name, "url": n.url}
        try:
            c = (_get(n.name, "/api/v1/systems/info") or {}).get("console", {})
            row.update(reachable=True, model=c.get("model"), console_name=c.get("name"), timezone=c.get("timezone"))
        except NASError as e:
            row.update(reachable=False, error=str(e))
        res.append(row)
    return output(res or "No NAS configured (UNAS_DEVICES variable).")


@mcp.tool()
@_tool
def nas_summary(nas: str) -> str:
    """Summary of a NAS: pools, disks (state, temperature, bad sectors), shared drives, snapshots and backup tasks."""
    st = _get(nas, "/api/v2/storage") or {}
    shares = _get(nas, "/api/v1/systems/storage/shared") or []
    tasks = _get(nas, "/api/v1/remote-backup/tasks") or []
    tb = lambda b: round((b or 0) / 1e12, 2)
    return output({
        "pools": [{"status": p.get("status"), "raid": p.get("preferLevel"), "used_TB": tb(p.get("usage")), "capacity_TB": tb(p.get("capacity")),
                   "scrubbing": (p.get("dataScrubbing") or {}).get("status"),
                   "scrubbing_scheduled": ((p.get("dataScrubbing") or {}).get("schedule") or {}).get("enabled")} for p in st.get("pools", [])],
        "disks": [{"slot": d.get("slotId"), "state": d.get("state"), "model": (d.get("model") or "").strip(), "TB": tb(d.get("size")),
                   "temperature_C": d.get("temperature"), "power_on_hours": d.get("powerOnHours"), "bad_sectors": d.get("badSectorCount"),
                   "health_score": d.get("healthScore"), "risks": d.get("riskReasons")} for d in st.get("disks", [])],
        "shared_drives": [{"name": s.get("name"), "id": s.get("id"), "status": s.get("status"), "used_TB": tb(s.get("usage")),
                           "last_snapshot": (s.get("snapshot") or {}).get("lastSnapshotTime"),
                           "next_snapshot": (s.get("snapshot") or {}).get("nextSnapshotTime"),
                           "backup_tasks": s.get("remoteBackupTasks")} for s in shares],
        "backup_tasks": [{"id": t.get("id"), "name": t.get("name"), "last_run": (t.get("lastTaskRun") or {}).get("status")} for t in tasks],
    })


@mcp.tool()
@_tool
def storage(nas: str) -> str:
    """Full storage details: pools, RAID groups, disks, cache, scrubbing (GET /api/v2/storage)."""
    return output(_get(nas, "/api/v2/storage"))


@mcp.tool()
@_tool
def shared_drives(nas: str) -> str:
    """Shared drives with quota, usage, security and snapshot settings."""
    return output(_get(nas, "/api/v1/systems/storage/shared"))


@mcp.tool()
@_tool
def snapshots(nas: str) -> str:
    """Snapshot settings and state for every shared drive (schedule, last, next, count)."""
    return output(_get(nas, "/api/v1/systems/snapshot"))


@mcp.tool()
@_tool
def list_backup_tasks(nas: str) -> str:
    """List remote backup tasks (to another UNAS, S3, B2, Wasabi, Google Drive, OneDrive, Dropbox, UniFi Cloud Storage) with their last run."""
    return output(_get(nas, "/api/v1/remote-backup/tasks"))


@mcp.tool()
@_tool
def get_backup_task(nas: str, task_id: str) -> str:
    """Details of one backup task (source, destination, schedule, last run, report)."""
    return output(_get(nas, f"/api/v1/remote-backup/tasks/{urllib.parse.quote(task_id)}"))


@mcp.tool()
@_tool
def list_backup_accounts(nas: str) -> str:
    """Backup destination accounts stored on the NAS (secrets redacted)."""
    return output(_get(nas, "/api/v1/remote-backup/accounts?includeTasks=true"))


@mcp.tool()
@_tool
def check_backup_task(nas: str, task_id: str) -> str:
    """Test a backup task's connection to its destination (POST check-task). Does not start the backup."""
    code, data = _nas(nas).drive("POST", f"/api/v1/remote-backup/check-task/{urllib.parse.quote(task_id)}")
    return output({"http": code, "response": data})


@mcp.tool()
@_tool
def start_backup_task(nas: str, task_id: str, confirm: bool = False) -> str:
    """Run a backup task now. Without confirm=true, only returns the plan."""
    return _write(nas, "POST", f"/api/v1/remote-backup/run-task/{urllib.parse.quote(task_id)}", None, confirm, "start backup task")


@mcp.tool()
@_tool
def stop_backup_task(nas: str, task_id: str, confirm: bool = False) -> str:
    """Stop a running backup task. Without confirm=true, only returns the plan."""
    return _write(nas, "POST", f"/api/v1/remote-backup/stop-task/{urllib.parse.quote(task_id)}", None, confirm, "stop backup task")


@mcp.tool()
@_tool
def create_backup_task(nas: str, body: dict, confirm: bool = False) -> str:
    """Create a backup task (POST /api/v1/remote-backup/tasks). The body has the shape the Drive web UI sends:
    the safest start is an existing task read with get_backup_task. EXPERIMENTAL.
    Without confirm=true, only returns the plan."""
    return _write(nas, "POST", "/api/v1/remote-backup/tasks", body, confirm, "create backup task")


@mcp.tool()
@_tool
def update_backup_task(nas: str, task_id: str, body: dict, confirm: bool = False) -> str:
    """Update a backup task (PATCH, only the fields given). Without confirm=true, only returns the plan."""
    return _write(nas, "PATCH", f"/api/v1/remote-backup/tasks/{urllib.parse.quote(task_id)}", body, confirm, "update backup task")


@mcp.tool()
@_tool
def delete_backup_task(nas: str, task_id: str, confirm: bool = False) -> str:
    """Delete a backup task (data already copied stays at the destination). Without confirm=true, only returns the plan."""
    return _write(nas, "DELETE", f"/api/v1/remote-backup/tasks/{urllib.parse.quote(task_id)}", None, confirm, "delete backup task")


@mcp.tool()
@_tool
def list_endpoints(filter: str = "") -> str:
    """Catalog of known UniFi Drive API paths (collected from the Drive 4.6 web UI), filterable by words.
    Paths are relative to /proxy/drive. Use with raw_request."""
    try:
        catalog = json.loads((HERE / "endpoints.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "endpoints.json not found."
    words = filter.lower().split()
    res = [f"{c['name']}  {c['path']}" for c in catalog if all(w in (c["name"] + " " + c["path"]).lower() for w in words)]
    return output(f"{len(res)} path(s)\n" + "\n".join(res))


@mcp.tool()
@_tool
def raw_request(nas: str, method: str, path: str, body: dict | list | None = None, confirm: bool = False) -> str:
    """Any request. path is relative to /proxy/drive (e.g. /api/v2/storage), or absolute if it starts with /proxy/.
    GET runs right away. Other methods return the plan first, then run with confirm=true."""
    method = method.upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        return "ERROR: method not allowed."
    if not path.startswith("/"):
        path = "/" + path
    full = path if path.startswith("/proxy/") else DRIVE + path
    if method == "GET":
        code, data = _nas(nas).request("GET", full)
        return output({"http": code, "response": data})
    return _write(nas, method, full, body, confirm, f"raw {method}")


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=LISTEN_HOST,
        port=PORT,
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=ALLOWED_HOSTS, allowed_origins=[]),
    )
