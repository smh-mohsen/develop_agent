"""MCP (Model Context Protocol) client: external tool servers for devagent.

Servers are configured in ``.devagent/settings.json`` under ``mcpServers``
(see project_settings.py for validation):

.. code-block:: json

    {
      "mcpServers": {
        "files": {"command": "npx",
                  "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
        "remote": {"url": "https://example.com/mcp",
                   "headers": {"Authorization": "Bearer ${REMOTE_TOKEN}"}}
      }
    }

Two transports, both stdlib-only (the project's only dependency stays the
OpenAI client):

- **stdio**: the server is a subprocess speaking newline-delimited
  JSON-RPC 2.0 on stdin/stdout.  Its environment is scrubbed of API keys
  and secrets (same scrubbing as hooks); only variables named explicitly
  in the server's ``env`` config are added back, and ``${VAR}`` references
  in ``env``/``headers`` values expand from the real environment so a
  secret need not be written into the settings file.
- **streamable HTTP**: JSON-RPC POSTed to ``url`` with urllib; both plain
  JSON and ``text/event-stream`` (SSE) responses are understood, and the
  ``Mcp-Session-Id`` / protocol-version headers are carried across calls.
  The optional server-initiated GET stream is not opened, so
  server-pushed notifications are not received.

On session start every configured server is connected in parallel
(initialize + tools/list, bounded by ``startup_timeout_s``); a server that
fails is reported in the status list and simply contributes no tools --
the built-in tools and other servers keep working.  Tools are exposed to
the model as ``mcp__<server>__<tool>`` with the server's own description
and input schema.  Calls are bounded by ``timeout_s``; a crash or timeout
becomes a clear error result for the model, never a hung turn.

Permission gating is not decided here: agent.dispatch classifies MCP
tools like every other tool (ask by default, project rules and hooks
apply, plan/review mode excludes them).
"""

import hashlib
import json
import os
import queue
import re
import signal
import subprocess
import threading
import urllib.error
import urllib.request

from . import __version__, project_settings

PROTOCOL_VERSION = "2025-03-26"
CLIENT_INFO = {"name": "devagent", "version": __version__}
DEFAULT_STARTUP_TIMEOUT_S = 10
DEFAULT_CALL_TIMEOUT_S = 60
MAX_RESULT_CHARS = 30_000
MAX_TOOL_PAGES = 20
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


class McpError(Exception):
    """An MCP server/transport failure, phrased for the model and user."""


def is_mcp_tool(name):
    return isinstance(name, str) and name.startswith("mcp__")


def _expand_env_refs(value, server_name):
    """Expand ${VAR} from the real environment; missing var is an error,
    never a silent empty secret."""
    def replace(match):
        var = match.group(1)
        if var not in os.environ:
            raise McpError(
                f"MCP server '{server_name}': environment variable "
                f"{var} referenced in settings is not set")
        return os.environ[var]
    return _ENV_REF.sub(replace, value)


def _exposed_name(server, tool, taken):
    """mcp__<server>__<tool>, sanitised to the function-name alphabet the
    model APIs accept (letters, digits, '_' and '-', max 64 chars)."""
    base = f"mcp__{server}__{tool}"
    clean = re.sub(r"[^A-Za-z0-9_-]", "_", base)
    if len(clean) > 64 or clean in taken:
        digest = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8]
        clean = clean[:55] + "_" + digest
    return clean


def _tool_spec(exposed, tool):
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict) or schema.get("type") != "object":
        schema = {"type": "object", "properties": {}}
    else:
        schema = dict(schema)
        if not isinstance(schema.get("properties"), dict):
            schema["properties"] = {}
    description = tool.get("description") or tool.get("title") or ""
    return {"type": "function", "function": {
        "name": exposed,
        "description": str(description)[:2000],
        "parameters": schema}}


def format_tool_result(server, tool, result):
    """MCP tools/call result -> text for the model. Raises McpError when
    the server flagged isError, so dispatch reports a tool error."""
    if not isinstance(result, dict):
        raise McpError(f"MCP server '{server}' returned a malformed "
                       f"result for tool '{tool}'")
    parts = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource":
            resource = item.get("resource") or {}
            if resource.get("text") is not None:
                parts.append(str(resource["text"]))
            else:
                parts.append(f"[resource: {resource.get('uri', '?')}]")
        elif kind in ("image", "audio"):
            parts.append(f"[{kind} content from MCP server '{server}' "
                         "omitted: not forwarded to the model]")
        else:
            parts.append(f"[{kind or 'unknown'} content from MCP server "
                         f"'{server}' omitted]")
    structured = result.get("structuredContent")
    if structured is not None:
        parts.append(json.dumps(structured, ensure_ascii=False, indent=2))
    text = "\n".join(p for p in parts if p != "")
    if len(text) > MAX_RESULT_CHARS:
        text = (text[:MAX_RESULT_CHARS]
                + f"\n[truncated: MCP result was {len(text)} chars]")
    if result.get("isError"):
        raise McpError(text or f"MCP tool '{tool}' on server '{server}' "
                               "reported an error")
    return text if text else "(MCP tool returned no content)"


class _JsonRpcError(McpError):
    def __init__(self, server, error):
        self.code = error.get("code") if isinstance(error, dict) else None
        message = error.get("message") if isinstance(error, dict) else error
        super().__init__(f"MCP server '{server}' error"
                         + (f" {self.code}" if self.code is not None else "")
                         + f": {message}")


# ----------------------------------------------------------------------
# stdio transport
# ----------------------------------------------------------------------

class _StdioClient:
    def __init__(self, name, config, project_dir):
        self.name = name
        self.config = config
        self.project_dir = project_dir
        self.proc = None
        self._next_id = 0
        self._pending = {}          # id -> queue.Queue
        self._lock = threading.Lock()
        self._stderr_tail = []
        self.dead_error = None

    def start(self, deadline_s):
        command = [self.config["command"]] + list(self.config.get("args") or [])
        env = project_settings.scrubbed_env()
        for key, value in (self.config.get("env") or {}).items():
            env[key] = _expand_env_refs(value, self.name)
        kwargs = dict(cwd=self.project_dir, stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                      text=True, encoding="utf-8", errors="replace", env=env)
        if os.name != "nt":
            kwargs["start_new_session"] = True  # killable as a tree
        try:
            self.proc = subprocess.Popen(command, **kwargs)
        except OSError as e:
            raise McpError(f"MCP server '{self.name}' failed to start "
                           f"({command[0]}): {e}")
        threading.Thread(target=self._read_loop, daemon=True,
                         name=f"mcp-{self.name}-stdout").start()
        threading.Thread(target=self._stderr_loop, daemon=True,
                         name=f"mcp-{self.name}-stderr").start()
        return self._handshake(deadline_s)

    def _stderr_loop(self):
        try:
            for line in self.proc.stderr:
                self._stderr_tail.append(line.rstrip())
                del self._stderr_tail[:-20]
        except Exception:
            pass

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue  # server chatter on stdout is not protocol
                self._deliver(message)
        except Exception:
            pass
        # EOF: the server exited or closed stdout. Fail every waiter now
        # instead of letting calls hang until their timeout.
        code = self.proc.poll() if self.proc else None
        tail = "; ".join(self._stderr_tail[-3:])
        self.dead_error = (
            f"MCP server '{self.name}' exited"
            + (f" with code {code}" if code is not None else "")
            + (f": {tail}" if tail else ""))
        with self._lock:
            pending, self._pending = self._pending, {}
        for waiter in pending.values():
            waiter.put(("error", McpError(self.dead_error)))

    def _deliver(self, message):
        if not isinstance(message, dict):
            return
        if "method" in message and "id" in message:
            # Server -> client request. Only ping is supported; anything
            # else (sampling, roots, elicitation) gets a clean refusal.
            if message["method"] == "ping":
                self._send({"jsonrpc": "2.0", "id": message["id"],
                            "result": {}})
            else:
                self._send({"jsonrpc": "2.0", "id": message["id"],
                            "error": {"code": -32601,
                                      "message": "method not supported "
                                                 "by this client"}})
            return
        waiter = None
        with self._lock:
            waiter = self._pending.pop(message.get("id"), None)
        if waiter is not None:
            waiter.put(("message", message))

    def _send(self, message):
        line = json.dumps(message, ensure_ascii=False) + "\n"
        with self._lock:
            if self.proc is None or self.proc.poll() is not None:
                raise McpError(self.dead_error
                               or f"MCP server '{self.name}' is not running")
            try:
                self.proc.stdin.write(line)
                self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as e:
                raise McpError(f"MCP server '{self.name}' pipe broke: {e}")

    def request(self, method, params, timeout_s):
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            waiter = queue.Queue(maxsize=1)
            self._pending[request_id] = waiter
        try:
            self._send({"jsonrpc": "2.0", "id": request_id,
                        "method": method, "params": params or {}})
        except McpError:
            with self._lock:
                self._pending.pop(request_id, None)
            raise
        try:
            kind, payload = waiter.get(timeout=timeout_s)
        except queue.Empty:
            with self._lock:
                self._pending.pop(request_id, None)
            raise McpError(f"MCP server '{self.name}' did not answer "
                           f"{method} within {timeout_s:g}s")
        if kind == "error":
            raise payload
        if "error" in payload:
            raise _JsonRpcError(self.name, payload["error"])
        return payload.get("result") or {}

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method,
                    "params": params or {}})

    def _handshake(self, deadline_s):
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, deadline_s)
        self.notify("notifications/initialized")
        return result

    def close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID",
                                str(proc.pid)], capture_output=True,
                               timeout=5)
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                if os.name != "nt":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass


# ----------------------------------------------------------------------
# streamable HTTP transport
# ----------------------------------------------------------------------

class _HttpClient:
    def __init__(self, name, config, project_dir):
        self.name = name
        self.config = config
        self.url = config["url"]
        self.session_id = None
        self.protocol_version = None
        self._next_id = 0
        self._lock = threading.Lock()

    def start(self, deadline_s):
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        }, deadline_s)
        self.protocol_version = result.get("protocolVersion") \
            or PROTOCOL_VERSION
        try:
            self.notify("notifications/initialized", timeout_s=deadline_s)
        except McpError:
            pass  # some servers do not want the notification POST
        return result

    def _headers(self):
        headers = {}
        for key, value in (self.config.get("headers") or {}).items():
            headers[key] = _expand_env_refs(value, self.name)
        headers["Content-Type"] = "application/json"
        headers["Accept"] = "application/json, text/event-stream"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    def _post(self, payload, timeout_s):
        request = urllib.request.Request(
            self.url, data=json.dumps(payload).encode("utf-8"),
            headers=self._headers(), method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as resp:
                session = resp.headers.get("Mcp-Session-Id")
                if session:
                    self.session_id = session
                body = resp.read().decode("utf-8", "replace")
                return resp.status, resp.headers.get("Content-Type", ""), body
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace") if e.fp else ""
            message = self._parse_body(body, payload.get("id"))
            if isinstance(message, dict) and "error" in message:
                raise _JsonRpcError(self.name, message["error"])
            raise McpError(f"MCP server '{self.name}' HTTP {e.code}: "
                           f"{body.strip()[:300] or e.reason}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise McpError(f"MCP server '{self.name}' unreachable "
                           f"({self.url}): {e}")

    @staticmethod
    def _parse_body(body, request_id):
        """Plain JSON or an SSE stream; return the message for request_id."""
        body = (body or "").strip()
        if not body:
            return None
        try:
            return json.loads(body)
        except ValueError:
            pass
        found = None
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            try:
                message = json.loads(line[5:].strip())
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == request_id:
                found = message
        return found

    def request(self, method, params, timeout_s):
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
        status, _ctype, body = self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method,
             "params": params or {}}, timeout_s)
        message = self._parse_body(body, request_id)
        if message is None:
            raise McpError(f"MCP server '{self.name}' sent no response "
                           f"to {method} (HTTP {status})")
        if "error" in message:
            raise _JsonRpcError(self.name, message["error"])
        return message.get("result") or {}

    def notify(self, method, params=None, timeout_s=10):
        self._post({"jsonrpc": "2.0", "method": method,
                    "params": params or {}}, timeout_s)

    def close(self):
        if not self.session_id:
            return
        session, self.session_id = self.session_id, None
        try:
            headers = self._headers()
            headers["Mcp-Session-Id"] = session
            request = urllib.request.Request(self.url, headers=headers,
                                             method="DELETE")
            urllib.request.urlopen(request, timeout=3).close()
        except Exception:
            pass  # session teardown is best-effort


# ----------------------------------------------------------------------
# Manager: every configured server for one project/session
# ----------------------------------------------------------------------

class _Server:
    def __init__(self, name, config):
        self.name = name
        self.config = config
        self.transport = "http" if config.get("url") else "stdio"
        self.client = None
        self.status = "stopped"     # connected | error | disabled | stopped
        self.error = None
        self.tools = {}             # exposed name -> (tool name, spec)


class McpManager:
    """Owns the MCP servers of one project directory.

    ``ensure_current()`` (re)connects whenever the ``mcpServers`` section
    of the settings file changed since the last connect, so editing the
    settings page or the file takes effect on the next turn without a
    restart.  A manager built with an explicit ``config`` (tests) does
    not read the file.
    """

    def __init__(self, project_dir, config=None):
        self.project_dir = os.path.abspath(project_dir)
        self._config_override = config
        self._fingerprint = None
        self._config_error = None
        self._servers = {}
        self._lock = threading.RLock()

    # -- lifecycle ------------------------------------------------------

    def ensure_current(self, force=False):
        """Connect/reconnect if the configured servers changed."""
        with self._lock:
            if self._config_override is not None:
                config, error = self._config_override, None
            else:
                try:
                    settings = project_settings.load_settings(
                        self.project_dir)
                    config = project_settings.mcp_servers_of(settings)
                    error = None
                except project_settings.ProjectSettingsError as e:
                    config, error = {}, str(e)
            fingerprint = json.dumps(config, sort_keys=True,
                                     ensure_ascii=False) + "|" + (error or "")
            if not force and fingerprint == self._fingerprint:
                return self.status()
            self._close_locked()
            self._fingerprint = fingerprint
            self._config_error = error
            self._servers = {name: _Server(name, cfg)
                             for name, cfg in config.items()}
            enabled = [s for s in self._servers.values()
                       if not s.config.get("disabled")]
            for server in self._servers.values():
                if server.config.get("disabled"):
                    server.status = "disabled"
            if enabled:
                threads = [threading.Thread(
                    target=self._connect, args=(server,), daemon=True,
                    name=f"mcp-connect-{server.name}")
                    for server in enabled]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            return self.status()

    def _connect(self, server):
        config = server.config
        startup = float(config.get("startup_timeout_s")
                        or DEFAULT_STARTUP_TIMEOUT_S)
        client = (_HttpClient(server.name, config, self.project_dir)
                  if server.transport == "http"
                  else _StdioClient(server.name, config, self.project_dir))
        try:
            client.start(startup)
            tools = []
            cursor = None
            for _ in range(MAX_TOOL_PAGES):
                params = {"cursor": cursor} if cursor else {}
                result = client.request("tools/list", params, startup)
                tools.extend(result.get("tools") or [])
                cursor = result.get("nextCursor")
                if not cursor:
                    break
        except Exception as e:  # one bad server must not break the rest
            server.status = "error"
            server.error = str(e) if isinstance(e, McpError) \
                else f"{type(e).__name__}: {e}"
            try:
                client.close()
            except Exception:
                pass
            return
        server.client = client
        taken = set()
        for tool in tools:
            if not isinstance(tool, dict) or not tool.get("name"):
                continue
            exposed = _exposed_name(server.name, str(tool["name"]), taken)
            taken.add(exposed)
            server.tools[exposed] = (str(tool["name"]),
                                     _tool_spec(exposed, tool))
        server.status = "connected"
        server.error = None

    def _close_locked(self):
        for server in self._servers.values():
            if server.client is not None:
                try:
                    server.client.close()
                except Exception:
                    pass
                server.client = None
            if server.status == "connected":
                server.status = "stopped"
            server.tools = {}

    def close(self):
        with self._lock:
            self._close_locked()
            self._fingerprint = None

    # -- model-facing surface -------------------------------------------

    def specs(self):
        """OpenAI-format tool specs for every connected server's tools."""
        with self._lock:
            out = []
            for server in self._servers.values():
                if server.status == "connected":
                    out.extend(spec for _tool, spec in server.tools.values())
            return out

    def has_tool(self, exposed):
        with self._lock:
            return any(exposed in s.tools and s.status == "connected"
                       for s in self._servers.values())

    def required_args(self, exposed):
        with self._lock:
            for server in self._servers.values():
                if exposed in server.tools:
                    params = server.tools[exposed][1]["function"]["parameters"]
                    required = params.get("required")
                    return list(required) if isinstance(required, list) else []
            return []

    def call(self, exposed, args):
        """Run one MCP tool; returns model-facing text or raises McpError."""
        with self._lock:
            found = None
            for server in self._servers.values():
                if exposed in server.tools:
                    found = (server, server.tools[exposed][0])
                    break
        if found is None:
            raise McpError(f"MCP tool '{exposed}' is not available "
                           "(server not connected or tool unknown)")
        server, tool = found
        if server.client is None or server.status != "connected":
            raise McpError(f"MCP server '{server.name}' is not connected"
                           + (f": {server.error}" if server.error else ""))
        timeout = float(server.config.get("timeout_s")
                        or DEFAULT_CALL_TIMEOUT_S)
        result = server.client.request(
            "tools/call", {"name": tool, "arguments": args or {}}, timeout)
        return format_tool_result(server.name, tool, result)

    def status(self):
        with self._lock:
            out = []
            if self._config_error:
                out.append({"name": "(settings)", "transport": "-",
                            "status": "error", "error": self._config_error,
                            "tools": [], "tool_count": 0})
            for server in self._servers.values():
                # A stdio server that died after connecting reports its
                # exit here instead of pretending to be connected.
                status, error = server.status, server.error
                client = server.client
                if status == "connected" and client is not None:
                    if getattr(client, "dead_error", None):
                        status, error = "error", client.dead_error
                    else:
                        proc = getattr(client, "proc", None)
                        if proc is not None and proc.poll() is not None:
                            status = "error"
                            error = (f"MCP server '{server.name}' exited "
                                     f"with code {proc.poll()}")
                out.append({
                    "name": server.name,
                    "transport": server.transport,
                    "status": status,
                    "error": error,
                    "tools": sorted(server.tools) if status == "connected"
                             else [],
                    "tool_count": len(server.tools)
                                  if status == "connected" else 0,
                })
            return out
