#!/usr/bin/env python3
"""Echo — Paid web-based uptime monitoring.

Monitor your websites, get alerted when they go down, and show a
beautiful status page to your customers.

Usage:
    echo init myproject          # Create a new monitoring project
    echo add https://example.com  # Add a URL to monitor
    echo list                     # List all monitored URLs
    echo remove https://example.com  # Remove a URL
    echo start                    # Start the web dashboard + checker
    echo status                   # Show current status of all URLs
    echo --help
    echo --version
"""

import argparse
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse

__version__ = "0.1.0"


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


def load_config(project_dir: str | None = None) -> dict:
    if project_dir is None:
        project_dir = find_project_root()
    cfg_path = os.path.join(project_dir, CONFIG_FILE)
    if not os.path.exists(cfg_path):
        return {"name": "untitled", "urls": [], "interval": DEFAULT_INTERVAL,
                "timeout": DEFAULT_TIMEOUT, "webhook": "", "locations": ["default"]}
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
                # Check if it was up before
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
        except Exception:
            pass  # Webhook failures are silent


# ── Web dashboard ──────────────────────────────────────────────────────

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
        url_results = [r for r in results if r.url == url]
        latest = url_results[0] if url_results else None
        status = latest.status if latest else "unknown"
        ms = f"{latest.response_time_ms:.0f}ms" if latest else "—"
        badge = ("[UP]" if status == "up" else "[DOWN]" if status == "down" else "[?]")
        rows += f"""
        <tr>
            <td>{badge}</td>
            <td><strong>{label}</strong></td>
            <td>{status}</td>
            <td>{ms}</td>
            <td>{latest.timestamp.split("T")[1][:8] if latest else "—"}</td>
        </tr>"""

    alert_html = ""
    for a in alerts[-5:]:
        icon = "[DOWN]" if a["status"] == "down" else "[WARN]"
        alert_html += f"<li>{icon} {a['url']} — {a.get('error', a['status'])} at {a['timestamp'][:19]}</li>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{config.get('name', 'Echo')} — Status</title>
<style>
  * {{ margin: 0; padding: 0; box-sizing: border-box; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
         background: #0f172a; color: #e2e8f0; padding: 2rem; }}
  .container {{ max-width: 800px; margin: 0 auto; }}
  h1 {{ font-size: 1.8rem; margin-bottom: 0.5rem; }}
  .subtitle {{ color: #94a3b8; margin-bottom: 2rem; }}
  .summary {{ display: flex; gap: 1.5rem; margin-bottom: 2rem; }}
  .stat {{ background: #1e293b; padding: 1rem 1.5rem; border-radius: 8px; flex: 1; }}
  .stat .num {{ font-size: 2rem; font-weight: 700; }}
  .stat .label {{ font-size: 0.8rem; color: #94a3b8; text-transform: uppercase; }}
  .stat.up .num {{ color: #22c55e; }}
  .stat.down .num {{ color: #ef4444; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 8px; overflow: hidden; }}
  th, td {{ padding: 0.75rem 1rem; text-align: left; border-bottom: 1px solid #334155; }}
  th {{ background: #334155; color: #94a3b8; font-size: 0.8rem; text-transform: uppercase; }}
  .alerts {{ margin-top: 2rem; background: #1e293b; padding: 1rem 1.5rem; border-radius: 8px; }}
  .alerts h3 {{ margin-bottom: 0.5rem; }}
  .alerts ul {{ list-style: none; }}
  .alerts li {{ padding: 0.25rem 0; font-size: 0.9rem; }}
  .footer {{ margin-top: 2rem; color: #475569; font-size: 0.8rem; text-align: center; }}
</style>
</head>
<body>
<div class="container">
  <h1>{config.get('name', 'Echo')} Status</h1>
  <p class="subtitle">Live monitoring — auto-refreshes every {config.get('interval', 60)}s</p>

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
    <tr><th>Status</th><th>Service</th><th>State</th><th>Response</th><th>Last Check</th></tr>
    {rows}
  </table>

  <div class="alerts">
    <h3>Recent Alerts</h3>
    <ul>{"".join(alert_html) if alert_html else "<li>No recent alerts</li>"}</ul>
  </div>

  <div class="footer">Powered by Echo — <a href="https://manta.build" style="color:#6366f1;">manta.build</a></div>
</div>
<script>setTimeout(function(){{ location.reload(); }}, {config.get('interval', 60) * 1000});</script>
</body>
</html>"""


class EchoHandler(SimpleHTTPRequestHandler):
    """HTTP handler that serves the Echo dashboard."""

    def __init__(self, *args, **kwargs):
        self.checker: UptimeChecker | None = None
        super().__init__(*args, **kwargs)

    def do_GET(self):
        if self.path == "/" or self.path == "/status":
            self._serve_status()
        elif self.path == "/api/status":
            self._serve_api()
        elif self.path == "/api/alerts":
            self._serve_alerts_api()
        elif self.path.startswith("/static/"):
            super().do_GET()
        else:
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()

    def _serve_status(self):
        if not self.checker:
            self.send_error(503, "Checker not running")
            return
        config = load_config(self.checker.project_dir)
        results = self.checker.latest_results
        history = self.checker.history
        alerts = self.checker.alerts
        html = _render_status_page(config, results, history, alerts)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(html.encode())

    def _serve_api(self):
        if not self.checker:
            self.send_error(503)
            return
        results = [r.to_dict() for r in self.checker.latest_results]
        data = json.dumps({"results": results, "count": len(results)})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data.encode())

    def _serve_alerts_api(self):
        if not self.checker:
            self.send_error(503)
            return
        data = json.dumps({"alerts": self.checker.alerts[-20:]})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data.encode())

    def log_message(self, format, *args):
        """Quieter logging."""
        if args[0] == "GET" and args[1] in ("/", "/status", "/api/status"):
            return  # Skip health check noise
        super().log_message(format, *args)


def run_server(project_dir: str, port: int = DEFAULT_PORT):
    """Start the Echo web server with background checker."""
    checker = UptimeChecker(project_dir)
    checker.start()

    # Patch the handler with our checker
    handler = EchoHandler
    handler.checker = checker
    handler.project_dir = project_dir

    # Change to project dir so static files resolve
    os.chdir(project_dir)

    server = HTTPServer(("0.0.0.0", port), handler)

    def shutdown(sig, frame):
        print("\nShutting down Echo...", file=sys.stderr)
        checker.stop()
        server.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    print(f"Echo dashboard: http://localhost:{port}", file=sys.stderr)
    print(f"Status page:   http://localhost:{port}/status", file=sys.stderr)
    print(f"API:           http://localhost:{port}/api/status", file=sys.stderr)
    print("Press Ctrl+C to stop.\n", file=sys.stderr)

    server.serve_forever()


# ── CLI ─────────────────────────────────────────────────────────────────

def cmd_init(args):
    """Initialize a new Echo project."""
    name = args.name
    project_dir = os.path.join(os.getcwd(), name)
    if os.path.exists(project_dir):
        print(f"Error: directory already exists: {project_dir}", file=sys.stderr)
        sys.exit(2)
    os.makedirs(os.path.join(project_dir, DATA_DIR))
    config = {
        "name": name,
        "urls": [],
        "interval": args.every or DEFAULT_INTERVAL,
        "timeout": args.timeout or DEFAULT_TIMEOUT,
        "webhook": "",
        "locations": ["default"],
    }
    save_config(config, project_dir)
    print(f"✓ Created Echo project '{name}' at {project_dir}")
    print(f"  Add URLs: echo add https://example.com --project {name}")
    print(f"  Start:    echo start --project {name}")


def cmd_add(args):
    """Add a URL to monitor."""
    project_dir = find_project_root()
    if args.project:
        project_dir = os.path.join(os.getcwd(), args.project)
    config = load_config(project_dir)
    url = args.url
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    # Check for duplicates
    existing = [e if isinstance(e, str) else e.get("url", "") for e in config["urls"]]
    if url in existing:
        print(f"Already monitoring: {url}")
        return
    config["urls"].append(url)
    save_config(config, project_dir)
    print(f"✓ Added {url} to monitoring")


def cmd_remove(args):
    """Remove a URL from monitoring."""
    project_dir = find_project_root()
    if args.project:
        project_dir = os.path.join(os.getcwd(), args.project)
    config = load_config(project_dir)
    url = args.url
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    config["urls"] = [e for e in config["urls"]
                     if (e if isinstance(e, str) else e.get("url", "")) != url]
    save_config(config, project_dir)
    print(f"✓ Removed {url} from monitoring")


def cmd_list(args):
    """List all monitored URLs."""
    project_dir = find_project_root()
    if args.project:
        project_dir = os.path.join(os.getcwd(), args.project)
    config = load_config(project_dir)
    urls = config.get("urls", [])
    if not urls:
        print(f"No URLs monitored in '{config.get('name', 'untitled')}'")
        return
    print(f"Project: {config.get('name', 'untitled')}")
    print(f"Interval: {config.get('interval', 60)}s | Timeout: {config.get('timeout', 10)}s")
    if config.get("webhook"):
        print(f"Webhook: {config['webhook']}")
    print()
    for i, entry in enumerate(urls, 1):
        url = entry if isinstance(entry, str) else entry.get("url", "")
        label = entry if isinstance(entry, str) else entry.get("label", url)
        print(f"  {i}. {label}")


def cmd_start(args):
    """Start the Echo web dashboard."""
    project_dir = find_project_root()
    if args.project:
        project_dir = os.path.join(os.getcwd(), args.project)
    config = load_config(project_dir)
    if not config.get("urls"):
        print("Error: no URLs configured. Add some first: echo add <url>", file=sys.stderr)
        sys.exit(2)
    port = args.port or DEFAULT_PORT
    run_server(project_dir, port)


def cmd_status(args):
    """Show current status of all monitored URLs."""
    project_dir = find_project_root()
    if args.project:
        project_dir = os.path.join(os.getcwd(), args.project)
    config = load_config(project_dir)
    urls = config.get("urls", [])
    if not urls:
        print("No URLs configured.")
        return
    timeout = config.get("timeout", DEFAULT_TIMEOUT)
    print(f"Checking {len(urls)} URL(s)...")
    for entry in urls:
        url = entry if isinstance(entry, str) else entry.get("url", "")
        if not url:
            continue
        result = check_url(url, timeout)
        print(f"  {result.status.upper():5s}  {url}  ({result.response_time_ms:.0f}ms)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="echo",
        description="Paid web-based uptime monitoring. "
                    "Monitor your sites, get alerted on downtime, "
                    "show a status page to your customers.",
        epilog="Examples:\n"
               "  echo init myproject\n"
               "  echo add example.com --project myproject\n"
               "  echo start --project myproject --port 8080\n"
               "  echo status",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version",
                        version=f"echo {__version__}")

    sub = subparsers = parser.add_subparsers(dest="command", required=True)

    # init
    p = subparsers.add_parser("init", help="Create a new Echo project")
    p.add_argument("name", help="Project name")
    p.add_argument("--every", type=int, help="Check interval in seconds")
    p.add_argument("--timeout", type=int, help="Request timeout in seconds")

    # add
    p = subparsers.add_parser("add", help="Add a URL to monitor")
    p.add_argument("url", help="URL to monitor")
    p.add_argument("--project", help="Project directory")

    # remove
    p = subparsers.add_parser("remove", help="Remove a URL from monitoring")
    p.add_argument("url", help="URL to remove")
    p.add_argument("--project", help="Project directory")

    # list
    p = subparsers.add_parser("list", help="List monitored URLs")
    p.add_argument("--project", help="Project directory")

    # start
    p = subparsers.add_parser("start", help="Start the Echo web dashboard")
    p.add_argument("--port", type=int, default=DEFAULT_PORT,
                   help=f"Web server port (default: {DEFAULT_PORT})")
    p.add_argument("--project", help="Project directory")

    # status
    p = subparsers.add_parser("status", help="Check current status of all URLs")
    p.add_argument("--project", help="Project directory")

    args = parser.parse_args(argv)

    commands = {
        "init": cmd_init,
        "add": cmd_add,
        "remove": cmd_remove,
        "list": cmd_list,
        "start": cmd_start,
        "status": cmd_status,
    }

    cmd = commands.get(args.command)
    if cmd:
        cmd(args)
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
