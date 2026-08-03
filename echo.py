#!/usr/bin/env python3
"""Echo — Paid web-based uptime monitoring.

Monitor your websites, get alerted when they go down, and show a
beautiful status page to your customers.

Usage:
    echo init myproject              # Create a new monitoring project
    echo add https://example.com     # Add a URL to monitor
    echo add example.com --label "My Site"  # Add with a friendly label
    echo list                        # List all monitored URLs
    echo remove https://example.com  # Remove a URL
    echo maintenance https://example.com  # Toggle maintenance mode
    echo config                      # Show project configuration
    echo start                       # Start the web dashboard + checker
    echo status                      # Show current status of all URLs
    echo --help
    echo --version
"""

import argparse
import json
import os
import signal
import smtplib
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.mime.text import MIMEText
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

__version__ = "0.2.0"


# ── Constants ───────────────────────────────────────────────────────────

DEFAULT_PORT = 8080
DEFAULT_INTERVAL = 60  # seconds
DEFAULT_TIMEOUT = 10   # seconds
DATA_DIR = "data"
CONFIG_FILE = "echo.json"
HISTORY_FILE = "history.json"
ALERTS_FILE = "alerts.json"


# ── Data structures ─────────────────────────────────────────────────────

class CheckResult:
    """Result of a single uptime check."""

    def __init__(self, url: str, status: str, status_code: int = 0,
                 response_time_ms: float = 0.0, error: str = "",
                 location: str = "default"):
        self.url = url
        self.status = status
        self.status_code = status_code
        self.response_time_ms = response_time_ms
        self.error = error
        self.location = location
        self.timestamp = datetime.now(timezone.utc).isoformat()

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "status": self.status,
            "status_code": self.status_code,
            "response_time_ms": round(self.response_time_ms, 1),
            "error": self.error,
            "location": self.location,
            "timestamp": self.timestamp,
        }


# ── Core checker ────────────────────────────────────────────────────────

def check_url(url: str, timeout: int = DEFAULT_TIMEOUT,
              location: str = "default") -> CheckResult:
    """Check if a URL is reachable."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    start = time.monotonic()
    try:
        req = urllib.request.Request(url, method="HEAD")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            elapsed = (time.monotonic() - start) * 1000
            code = resp.status
            status = "up" if 200 <= code < 400 else "down"
            return CheckResult(url, status, code, elapsed, location=location)

    except urllib.error.HTTPError as e:
        elapsed = (time.monotonic() - start) * 1000
        code = e.code
        status = "up" if 200 <= code < 400 else "down"
        return CheckResult(url, status, code, elapsed, location=location)

    except urllib.error.URLError as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckResult(url, "down", 0, elapsed,
                          f"Connection failed: {e.reason}", location=location)

    except (socket.timeout, OSError) as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckResult(url, "down", 0, elapsed,
                          f"Timeout: {e}", location=location)

    except Exception as e:
        elapsed = (time.monotonic() - start) * 1000
        return CheckResult(url, "error", 0, elapsed, str(e), location=location)


# ── Project management ──────────────────────────────────────────────────

def find_project_root() -> str:
    """Walk up from cwd to find an echo.json project file."""
    cwd = os.getcwd()
    parent = cwd
    for _ in range(20):
        cfg = os.path.join(parent, CONFIG_FILE)
        if os.path.exists(cfg):
            return parent
        parent = os.path.dirname(parent)
        if parent == "/":
            break
    return cwd


def resolve_project_dir(project_arg: str | None = None) -> str:
    """Resolve a --project argument to an absolute directory path.

    If project_arg is an absolute path, use it directly.
    If it's a relative path, join with cwd.
    If None, walk up from cwd looking for echo.json.
    """
    if project_arg:
        p = os.path.abspath(project_arg)
        if os.path.isdir(p):
            return p
        # Maybe it's a project name — check if it exists as a subdirectory
        candidate = os.path.join(os.getcwd(), project_arg)
        if os.path.isdir(candidate):
            return candidate
        return p
    return find_project_root()


def load_config(project_dir: str) -> dict:
    cfg_path = os.path.join(project_dir, CONFIG_FILE)
    if not os.path.exists(cfg_path):
        return {"name": "untitled", "urls": [], "interval": DEFAULT_INTERVAL,
                "timeout": DEFAULT_TIMEOUT, "webhook": "", "locations": ["default"],
                "email": {}}
    with open(cfg_path) as f:
        return json.load(f)


def save_config(config: dict, project_dir: str):
    cfg_path = os.path.join(project_dir, CONFIG_FILE)
    with open(cfg_path, "w") as f:
        json.dump(config, f, indent=2)


def load_history(project_dir: str) -> dict:
    path = os.path.join(project_dir, DATA_DIR, HISTORY_FILE)
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        return json.load(f)


def save_history(history: dict, project_dir: str):
    path = os.path.join(project_dir, DATA_DIR, HISTORY_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(history, f, indent=2)


def load_alerts(project_dir: str) -> list:
    path = os.path.join(project_dir, DATA_DIR, ALERTS_FILE)
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return json.load(f)


def save_alerts(alerts: list, project_dir: str):
    path = os.path.join(project_dir, DATA_DIR, ALERTS_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(alerts, f, indent=2)


def is_in_maintenance(url: str, config: dict) -> bool:
    """Check if a URL is currently in maintenance mode."""
    for entry in config.get("urls", []):
        if isinstance(entry, dict):
            if entry.get("url") == url and entry.get("maintenance", False):
                return True
        elif entry == url:
            return False
    return False


# ── Email alerts ────────────────────────────────────────────────────────

def send_email_alert(alert: dict, email_config: dict):
    """Send an email alert via SMTP."""
    if not email_config or not email_config.get("to"):
        return
    try:
        to = email_config["to"]
        subject = f"[Echo] {alert['status'].upper()}: {alert['url']}"
        body = (
            f"Service: {alert['url']}\n"
            f"Status:  {alert['status']}\n"
            f"Error:   {alert.get('error', 'N/A')}\n"
            f"Time:    {alert['timestamp']}\n"
        )
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["To"] = to
        msg["From"] = email_config.get("from", "echo@manta.build")

        smtp_host = email_config.get("smtp_host", "localhost")
        smtp_port = email_config.get("smtp_port", 25)
        use_tls = email_config.get("use_tls", False)
        username = email_config.get("username", "")
        password = email_config.get("password", "")

        if use_tls:
            server = smtplib.SMTP(smtp_host, smtp_port)
            server.starttls()
        else:
            server = smtplib.SMTP(smtp_host, smtp_port)

        if username and password:
            server.login(username, password)

        server.send_message(msg)
        server.quit()
    except Exception as e:
        print(f"Email alert error: {e}", file=sys.stderr)


# ── Background checker ─────────────────────────────────────────────────

class UptimeChecker:
    """Background thread that checks URLs on an interval."""

    def __init__(self, project_dir: str):
        self.project_dir = project_dir
        self.config = load_config(project_dir)
        self.history = load_history(project_dir)
        self.alerts = load_alerts(project_dir)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._latest_results: list[CheckResult] = []

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def latest_results(self) -> list[CheckResult]:
        return self._latest_results

    def _run(self):
        while not self._stop.is_set():
            self.config = load_config(self.project_dir)
            urls = self.config.get("urls", [])
            interval = self.config.get("interval", DEFAULT_INTERVAL)
            timeout = self.config.get("timeout", DEFAULT_TIMEOUT)
            locations = self.config.get("locations", ["default"])

            results = []
            for entry in urls:
                url = entry if isinstance(entry, str) else entry.get("url", "")
                if not url:
                    continue
                # Skip maintenance mode URLs
                if is_in_maintenance(url, self.config):
                    continue
                for loc in locations:
                    result = check_url(url, timeout, loc)
                    results.append(result)
                    self._record_history(result)

            self._latest_results = results
            self._check_alerts(results)
            save_history(self.history, self.project_dir)
            save_alerts(self.alerts, self.project_dir)

            self._stop.wait(interval)

    def _record_history(self, result: CheckResult):
        key = f"{result.url}|{result.location}"
        if key not in self.history:
            self.history[key] = []
        self.history[key].append({
            "status": result.status,
            "response_time_ms": result.response_time_ms,
            "timestamp": result.timestamp,
        })
        # Keep last 24h of checks (at 60s interval = 1440 entries)
        if len(self.history[key]) > 1500:
            self.history[key] = self.history[key][-1500:]

    def _check_alerts(self, results: list[CheckResult]):
        """Check if any URL just went down and fire alerts."""
        for r in results:
            if r.status != "up":
                key = f"{r.url}|{r.location}"
                prev = self.history.get(key, [])
                if prev and prev[-1]["status"] == "up":
                    alert = {
                        "url": r.url,
                        "status": r.status,
                        "error": r.error,
                        "timestamp": r.timestamp,
                        "acknowledged": False,
                    }
                    self.alerts.append(alert)
                    self._fire_webhook(alert)
                    self._fire_email(alert)

    def _fire_webhook(self, alert: dict):
        webhook = self.config.get("webhook", "")
        if not webhook:
            return
        try:
            data = json.dumps(alert).encode()
            req = urllib.request.Request(
                webhook, data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
        except Exception as e:
            print(f"Webhook error: {e}", file=sys.stderr)

    def _fire_email(self, alert: dict):
        email_config = self.config.get("email", {})
        if not email_config.get("to"):
            return
        send_email_alert(alert, email_config)


# ── Web dashboard ──────────────────────────────────────────────────────

def _build_sparkline(history_entries: list) -> str:
    """Build an inline SVG sparkline from history data."""
    if not history_entries:
        return ""
    # Take last 100 entries for the sparkline
    points = history_entries[-100:]
    if len(points) < 2:
        return ""

    values = [p.get("response_time_ms", 0) for p in points]
    max_val = max(values) or 1
    w, h = 200, 30
    padding = 2
    plot_w = w - 2 * padding
    plot_h = h - 2 * padding

    coords = []
    for i, v in enumerate(values):
        x = padding + (i / max(len(values) - 1, 1)) * plot_w
        y = padding + plot_h - (v / max_val) * plot_h
        coords.append(f"{x:.1f},{y:.1f}")

    # Determine color based on last status
    last_status = points[-1].get("status", "up")
    color = "#22c55e" if last_status == "up" else "#ef4444"

    return (
        f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
        f'xmlns="http://www.w3.org/2000/svg">'
        f'<polyline fill="none" stroke="{color}" stroke-width="1.5" '
        f'points="{" ".join(coords)}"/>'
        f'</svg>'
    )


def _render_status_page(config: dict, results: list[CheckResult],
                        history: dict, alerts: list) -> str:
    """Render the HTML status page."""
    total = len(config.get("urls", []))
    up_count = sum(1 for r in results if r.status == "up")
    down_count = sum(1 for r in results if r.status != "up")
    uptime_pct = round((up_count / max(total, 1)) * 100, 1)

    rows = ""
    for entry in config.get("urls", []):
        url = entry if isinstance(entry, str) else entry.get("url", "")
        label = entry if isinstance(entry, str) else entry.get("label", url)
        if not url:
            continue
        maintenance = is_in_maintenance(url, config)
        url_results = [r for r in results if r.url == url]
        latest = url_results[0] if url_results else None
        status = "maintenance" if maintenance else (latest.status if latest else "unknown")
        ms = f"{latest.response_time_ms:.0f}ms" if latest and not maintenance else "-"

        if status == "up":
            badge = '<span class="badge up">Operational</span>'
        elif status == "maintenance":
            badge = '<span class="badge maint">Maintenance</span>'
        elif status == "down":
            badge = '<span class="badge down">Down</span>'
        else:
            badge = '<span class="badge unknown">Unknown</span>'

        # Build sparkline from history
        hist_key = f"{url}|default"
        hist_entries = history.get(hist_key, [])
        sparkline = _build_sparkline(hist_entries)

        rows += f"""
        <tr class="row-{status}">
            <td class="status-cell">{badge}</td>
            <td><strong>{label}</strong></td>
            <td class="ms-cell">{ms}</td>
            <td class="spark-cell">{sparkline}</td>
            <td class="time-cell">{latest.timestamp.split("T")[1][:8] if latest and not maintenance else "-"}</td>
        </tr>"""

    alert_html = ""
    for a in alerts[-5:]:
        icon = "&#x26A0;" if a["status"] == "down" else "&#x26A0;"
        alert_html += (
            f'<li class="alert-item">'
            f'<span class="alert-icon">{icon}</span> '
            f'<span class="alert-url">{a["url"]}</span> '
            f'<span class="alert-msg">{a.get("error", a["status"])}</span> '
            f'<span class="alert-time">{a["timestamp"][:19]}</span>'
            f'</li>'
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{config.get('name', 'Echo')} - Status</title>
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
         background: #0f172a; color: #e2e8f0; padding: 1.5rem; }}
  .container {{ max-width: 900px; margin: 0 auto; }}
  h1 {{ font-size: 1.6rem; margin-bottom: 0.25rem; }}
  .subtitle {{ color: #94a3b8; margin-bottom: 1.5rem; font-size: 0.9rem; }}
  .summary {{ display: flex; gap: 1rem; margin-bottom: 1.5rem; flex-wrap: wrap; }}
  .stat {{ background: #1e293b; padding: 0.75rem 1.25rem; border-radius: 8px; flex: 1; min-width: 100px; }}
  .stat .num {{ font-size: 1.6rem; font-weight: 700; }}
  .stat .label {{ font-size: 0.75rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; }}
  .stat.up .num {{ color: #22c55e; }}
  .stat.down .num {{ color: #ef4444; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 8px; overflow: hidden; }}
  th, td {{ padding: 0.6rem 0.75rem; text-align: left; border-bottom: 1px solid #334155; }}
  th {{ background: #334155; color: #94a3b8; font-size: 0.75rem; text-transform: uppercase; letter-spacing: 0.05em; }}
  .status-cell {{ width: 110px; }}
  .ms-cell {{ width: 70px; color: #94a3b8; font-size: 0.85rem; }}
  .spark-cell {{ width: 210px; }}
  .time-cell {{ width: 70px; color: #475569; font-size: 0.8rem; }}
  .badge {{ display: inline-block; padding: 0.15rem 0.5rem; border-radius: 4px; font-size: 0.75rem; font-weight: 600; }}
  .badge.up {{ background: #052e16; color: #22c55e; }}
  .badge.down {{ background: #450a0a; color: #ef4444; }}
  .badge.maint {{ background: #1e1b0e; color: #eab308; }}
  .badge.unknown {{ background: #1e293b; color: #64748b; }}
  .row-maintenance td {{ opacity: 0.6; }}
  .alerts {{ margin-top: 1.5rem; background: #1e293b; padding: 1rem 1.25rem; border-radius: 8px; }}
  .alerts h3 {{ margin-bottom: 0.5rem; font-size: 0.9rem; color: #94a3b8; text-transform: uppercase; letter-spacing: 0.05em; }}
  .alerts ul {{ list-style: none; }}
  .alert-item {{ padding: 0.3rem 0; font-size: 0.85rem; display: flex; gap: 0.5rem; align-items: baseline; }}
  .alert-icon {{ color: #ef4444; }}
  .alert-url {{ font-weight: 600; }}
  .alert-msg {{ color: #94a3b8; }}
  .alert-time {{ color: #475569; font-size: 0.75rem; margin-left: auto; }}
  .footer {{ margin-top: 1.5rem; color: #475569; font-size: 0.75rem; text-align: center; }}
  .footer a {{ color: #6366f1; }}
  @media (max-width: 600px) {{
    .spark-cell {{ display: none; }}
    .time-cell {{ display: none; }}
    .summary {{ flex-direction: column; }}
  }}
</style>
</head>
<body>
<div class="container">
  <h1>{config.get('name', 'Echo')} Status</h1>
  <p class="subtitle">Live monitoring &middot; auto-refreshes every {config.get('interval', 60)}s</p>

  <div class="summary">
    <div class="stat up">
      <div class="num">{up_count}</div>
      <div class="label">Operational</div>
    </div>
    <div class="stat down">
      <div class="num">{down_count}</div>
      <div class="label">Down</div>
    </div>
    <div class="stat">
      <div class="num">{uptime_pct}%</div>
      <div class="label">Uptime</div>
    </div>
  </div>

  <table>
    <tr><th>Status</th><th>Service</th><th>Response</th><th>24h Trend</th><th>Last Check</th></tr>
    {rows}
  </table>

  <div class="alerts">
    <h3>Recent Alerts</h3>
    <ul>{"".join(alert_html) if alert_html else "<li style='color:#475569;font-size:0.85rem;'>No recent alerts</li>"}</ul>
  </div>

  <div class="footer">Powered by Echo &middot; <a href="https://manta.build">manta.build</a></div>
</div>
<script>setTimeout(function(){{ location.reload(); }}, {config.get('interval', 60) * 1000});</script>
</body>
</html>"""


# ── HTTP server ─────────────────────────────────────────────────────────

class EchoServer:
    """HTTP server that serves the Echo dashboard with a background checker."""

    def __init__(self, project_dir: str, port: int = DEFAULT_PORT):
        self.project_dir = project_dir
        self.port = port
        self.checker = UptimeChecker(project_dir)
        self._server: HTTPServer | None = None

    def start(self):
        self.checker.start()

        # Change to project dir so static files resolve
        os.chdir(self.project_dir)

        # Create a handler bound to this server instance
        handler = self._make_handler()
        self._server = HTTPServer(("0.0.0.0", self.port), handler)

        def shutdown(sig, frame):
            print("\nShutting down Echo...", file=sys.stderr)
            self.checker.stop()
            if self._server:
                self._server.shutdown()
            sys.exit(0)

        signal.signal(signal.SIGINT, shutdown)
        signal.signal(signal.SIGTERM, shutdown)

        print(f"Echo dashboard: http://localhost:{self.port}", file=sys.stderr)
        print(f"Status page:   http://localhost:{self.port}/status", file=sys.stderr)
        print(f"API:           http://localhost:{self.port}/api/status", file=sys.stderr)
        print("Press Ctrl+C to stop.\n", file=sys.stderr)

        self._server.serve_forever()

    def _make_handler(self):
        """Create a request handler class bound to this server instance."""
        server = self

        class Handler(SimpleHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/" or self.path == "/status":
                    self._serve_status()
                elif self.path == "/api/status":
                    self._serve_api()
                elif self.path == "/api/alerts":
                    self._serve_alerts_api()
                elif self.path == "/api/history":
                    self._serve_history_api()
                elif self.path.startswith("/static/"):
                    super().do_GET()
                else:
                    self.send_response(302)
                    self.send_header("Location", "/")
                    self.end_headers()

            def _serve_status(self):
                config = load_config(server.checker.project_dir)
                results = server.checker.latest_results
                history = server.checker.history
                alerts = server.checker.alerts
                html = _render_status_page(config, results, history, alerts)
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(html.encode())

            def _serve_api(self):
                results = [r.to_dict() for r in server.checker.latest_results]
                data = json.dumps({"results": results, "count": len(results)})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data.encode())

            def _serve_alerts_api(self):
                data = json.dumps({"alerts": server.checker.alerts[-20:]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data.encode())

            def _serve_history_api(self):
                data = json.dumps({"history": server.checker.history})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(data.encode())

            def log_message(self, format, *args):
                if args[0] == "GET" and args[1] in ("/", "/status", "/api/status"):
                    return  # Skip health check noise
                super().log_message(format, *args)

        return Handler


# ── CLI commands ────────────────────────────────────────────────────────

def cmd_init(args):
    """Initialize a new Echo project."""
    name = args.name
    project_dir = os.path.join(os.getcwd(), name)
    if os.path.exists(project_dir):
        print(f"Error: directory already exists: {project_dir}", file=sys.stderr)
        print(f"  Use a different name, or run 'echo start' inside the existing project.", file=sys.stderr)
        sys.exit(2)
    os.makedirs(os.path.join(project_dir, DATA_DIR))
    config = {
        "name": name,
        "urls": [],
        "interval": args.every or DEFAULT_INTERVAL,
        "timeout": args.timeout or DEFAULT_TIMEOUT,
        "webhook": args.webhook or "",
        "locations": ["default"],
        "email": {},
    }
    if args.email_to:
        config["email"] = {
            "to": args.email_to,
            "from": args.email_from or "echo@manta.build",
            "smtp_host": args.smtp_host or "localhost",
            "smtp_port": args.smtp_port or 25,
            "use_tls": args.smtp_tls or False,
            "username": args.smtp_user or "",
            "password": args.smtp_pass or "",
        }
    save_config(config, project_dir)
    print(f"Created Echo project '{name}' at {project_dir}")
    print(f"  Add URLs: echo add https://example.com --project {name}")
    print(f"  Start:    echo start --project {name}")


def cmd_add(args):
    """Add a URL to monitor."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    url = args.url
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    # Check for duplicates
    existing = [e if isinstance(e, str) else e.get("url", "") for e in config["urls"]]
    if url in existing:
        print(f"Already monitoring: {url}")
        return
    if args.label:
        config["urls"].append({"url": url, "label": args.label})
    else:
        config["urls"].append(url)
    save_config(config, project_dir)
    label = args.label or url
    print(f"Added {label} to monitoring")


def cmd_remove(args):
    """Remove a URL from monitoring."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    url = args.url
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    before = len(config["urls"])
    config["urls"] = [e for e in config["urls"]
                     if (e if isinstance(e, str) else e.get("url", "")) != url]
    if len(config["urls"]) == before:
        print(f"Not monitoring: {url}")
        return
    save_config(config, project_dir)
    print(f"Removed {url} from monitoring")


def cmd_list(args):
    """List all monitored URLs."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    urls = config.get("urls", [])
    if not urls:
        print(f"No URLs monitored in '{config.get('name', 'untitled')}'")
        return
    print(f"Project: {config.get('name', 'untitled')}")
    print(f"Interval: {config.get('interval', 60)}s | Timeout: {config.get('timeout', 10)}s")
    if config.get("webhook"):
        print(f"Webhook: {config['webhook']}")
    if config.get("email", {}).get("to"):
        print(f"Email alerts: {config['email']['to']}")
    print()
    for i, entry in enumerate(urls, 1):
        url = entry if isinstance(entry, str) else entry.get("url", "")
        label = entry if isinstance(entry, str) else entry.get("label", url)
        maint = " [MAINTENANCE]" if (isinstance(entry, dict) and entry.get("maintenance")) else ""
        print(f"  {i}. {label}{maint}")


def cmd_start(args):
    """Start the Echo web dashboard."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    if not config.get("urls"):
        print("Error: no URLs configured. Add some first: echo add <url>", file=sys.stderr)
        sys.exit(2)
    port = args.port or DEFAULT_PORT
    server = EchoServer(project_dir, port)
    server.start()


def cmd_status(args):
    """Show current status of all monitored URLs."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    urls = config.get("urls", [])
    if not urls:
        print("No URLs configured.")
        return
    timeout = config.get("timeout", DEFAULT_TIMEOUT)
    print(f"Checking {len(urls)} URL(s)...")
    for entry in urls:
        url = entry if isinstance(entry, str) else entry.get("url", "")
        label = entry if isinstance(entry, str) else entry.get("label", url)
        if not url:
            continue
        if is_in_maintenance(url, config):
            print(f"  MAINT  {label}")
            continue
        result = check_url(url, timeout)
        print(f"  {result.status.upper():5s}  {label}  ({result.response_time_ms:.0f}ms)")


def cmd_maintenance(args):
    """Toggle maintenance mode for a URL."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    url = args.url
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    found = False
    for i, entry in enumerate(config["urls"]):
        entry_url = entry if isinstance(entry, str) else entry.get("url", "")
        if entry_url == url:
            found = True
            if isinstance(entry, str):
                # Convert to dict with maintenance flag
                config["urls"][i] = {"url": url, "label": url, "maintenance": True}
            else:
                entry["maintenance"] = not entry.get("maintenance", False)
            break

    if not found:
        print(f"Not monitoring: {url}")
        return

    save_config(config, project_dir)
    state = "enabled" if is_in_maintenance(url, config) else "disabled"
    print(f"Maintenance mode {state} for {url}")


def cmd_config(args):
    """Show project configuration."""
    project_dir = resolve_project_dir(args.project)
    config = load_config(project_dir)
    print(f"Project: {config.get('name', 'untitled')}")
    print(f"  Directory: {project_dir}")
    print(f"  Interval:  {config.get('interval', 60)}s")
    print(f"  Timeout:   {config.get('timeout', 10)}s")
    print(f"  URLs:      {len(config.get('urls', []))}")
    if config.get("webhook"):
        print(f"  Webhook:   {config['webhook']}")
    email = config.get("email", {})
    if email.get("to"):
        print(f"  Email:     {email['to']} (via {email.get('smtp_host', 'localhost')})")
    print()
    for i, entry in enumerate(config.get("urls", []), 1):
        url = entry if isinstance(entry, str) else entry.get("url", "")
        label = entry if isinstance(entry, str) else entry.get("label", url)
        maint = " [MAINTENANCE]" if (isinstance(entry, dict) and entry.get("maintenance")) else ""
        print(f"  {i}. {label}{maint}")


# ── Main CLI ─────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="echo",
        description="Paid web-based uptime monitoring. "
                    "Monitor your sites, get alerted on downtime, "
                    "show a status page to your customers.",
        epilog="Examples:\n"
               "  echo init myproject\n"
               "  echo add example.com --project myproject\n"
               "  echo add example.com --label \"My Site\"\n"
               "  echo start --project myproject --port 8080\n"
               "  echo status\n"
               "  echo maintenance example.com\n"
               "  echo config",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version",
                        version=f"echo {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p = sub.add_parser("init", help="Create a new Echo project")
    p.add_argument("name", help="Project name (creates a new directory)")
    p.add_argument("--every", type=int, help="Check interval in seconds")
    p.add_argument("--timeout", type=int, help="Request timeout in seconds")
    p.add_argument("--webhook", help="Webhook URL for downtime alerts")
    p.add_argument("--email-to", help="Email address for downtime alerts")
    p.add_argument("--email-from", help="Sender email address")
    p.add_argument("--smtp-host", help="SMTP server hostname")
    p.add_argument("--smtp-port", type=int, help="SMTP server port")
    p.add_argument("--smtp-tls", action="store_true", help="Use STARTTLS")
    p.add_argument("--smtp-user", help="SMTP username")
    p.add_argument("--smtp-pass", help="SMTP password")

    # add
    p = sub.add_parser("add", help="Add a URL to monitor")
    p.add_argument("url", help="URL to monitor")
    p.add_argument("--label", help="Friendly label for this URL")
    p.add_argument("--project", help="Project directory or name")

    # remove
    p = sub.add_parser("remove", help="Remove a URL from monitoring")
    p.add_argument("url", help="URL to remove")
    p.add_argument("--project", help="Project directory or name")

    # list
    p = sub.add_parser("list", help="List monitored URLs")
    p.add_argument("--project", help="Project directory or name")

    # start
    p = sub.add_parser("start", help="Start the Echo web dashboard")
    p.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help=f"Web server port (default: {DEFAULT_PORT})")
    p.add_argument("--project", help="Project directory or name")

    # status
    p = sub.add_parser("status", help="Check current status of all URLs")
    p.add_argument("--project", help="Project directory or name")

    # maintenance
    p = sub.add_parser("maintenance", help="Toggle maintenance mode for a URL")
    p.add_argument("url", help="URL to toggle maintenance mode")
    p.add_argument("--project", help="Project directory or name")

    # config
    p = sub.add_parser("config", help="Show project configuration")
    p.add_argument("--project", help="Project directory or name")

    args = parser.parse_args(argv)

    commands = {
        "init": cmd_init,
        "add": cmd_add,
        "remove": cmd_remove,
        "list": cmd_list,
        "start": cmd_start,
        "status": cmd_status,
        "maintenance": cmd_maintenance,
        "config": cmd_config,
    }

    cmd = commands.get(args.command)
    if cmd:
        cmd(args)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
