#!/usr/bin/env python3
"""Tests for Echo — paid web-based uptime monitoring."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

# Add parent to path for imports
ECHO_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ECHO_DIR)

from echo import (
    CheckResult, check_url, load_config, save_config,
    load_history, save_history, load_alerts, save_alerts,
    find_project_root, __version__,
)


# ── CheckResult tests ──────────────────────────────────────────────────

class TestCheckResult:
    def test_up_result(self):
        r = CheckResult("https://example.com", "up", 200, 45.2)
        assert r.status == "up"
        assert r.status_code == 200
        assert r.response_time_ms == 45.2

    def test_down_result(self):
        r = CheckResult("https://example.com", "down", 0, 100.0,
                        error="Connection refused")
        assert r.status == "down"
        assert r.error == "Connection refused"

    def test_error_result(self):
        r = CheckResult("https://example.com", "error", 0, 0.0,
                        error="Timeout", location="us-east")
        assert r.location == "us-east"

    def test_to_dict(self):
        r = CheckResult("https://example.com", "up", 200, 45.2)
        d = r.to_dict()
        assert d["url"] == "https://example.com"
        assert d["status"] == "up"
        assert d["status_code"] == 200
        assert d["response_time_ms"] == 45.2
        assert "timestamp" in d


# ── check_url tests ────────────────────────────────────────────────────

class TestCheckUrl:
    def test_reachable_url(self):
        """Test that check_url returns a CheckResult with correct fields."""
        # Use a simple TCP listener to verify the check works
        import socket
        import threading
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def accept_one():
            conn, _ = s.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        t = threading.Thread(target=accept_one, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=5)
        s.close()
        assert result.status == "up"
        assert result.status_code == 200
        assert result.response_time_ms > 0

    def test_https_added_automatically(self):
        """Test that HTTPS is auto-added for bare hostnames."""
        # Pass a bare hostname — the code should prepend https://
        result = check_url("example.com", timeout=2)
        # The URL in the result should have https:// prepended
        assert result.url.startswith("https://")
        assert "example.com" in result.url

    def test_bad_url(self):
        result = check_url("https://thissitedoesnotexist.xyz", timeout=5)
        assert result.status == "down"

    def test_timeout(self):
        """Test timeout with a slow server."""
        import socket
        import threading
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def accept_and_sleep():
            conn, _ = s.accept()
            # Accept the connection but don't send data — triggers timeout
            import time
            time.sleep(10)
            conn.close()
        t = threading.Thread(target=accept_and_sleep, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=2)
        s.close()
        assert result.status == "down"


# ── Config tests ───────────────────────────────────────────────────────

class TestConfig:
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = {
                "name": "testproj",
                "urls": ["https://example.com"],
                "interval": 60,
                "timeout": 10,
                "webhook": "",
                "locations": ["default"],
            }
            save_config(config, tmp)
            loaded = load_config(tmp)
            assert loaded["name"] == "testproj"
            assert loaded["urls"] == ["https://example.com"]

    def test_load_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = load_config(tmp)
            assert config["name"] == "untitled"
            assert config["urls"] == []


# ── History tests ──────────────────────────────────────────────────────

class TestHistory:
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            history = {"key": [{"status": "up", "response_time_ms": 50.0, "timestamp": "now"}]}
            save_history(history, tmp)
            loaded = load_history(tmp)
            assert loaded["key"][0]["status"] == "up"

    def test_load_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_history(tmp)
            assert loaded == {}


# ── Alerts tests ───────────────────────────────────────────────────────

class TestAlerts:
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            alerts = [{"url": "https://example.com", "status": "down", "timestamp": "now"}]
            save_alerts(alerts, tmp)
            loaded = load_alerts(tmp)
            assert len(loaded) == 1
            assert loaded[0]["url"] == "https://example.com"

    def test_load_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_alerts(tmp)
            assert loaded == []


# ── CLI tests ──────────────────────────────────────────────────────────

class TestCLI:
    def test_version(self):
        result = subprocess.run(
            [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "--version"],
            capture_output=True, text=True, cwd=ECHO_DIR,
        )
        assert result.returncode == 0
        assert __version__ in result.stdout

    def test_help(self):
        result = subprocess.run(
            [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "--help"],
            capture_output=True, text=True, cwd=ECHO_DIR,
        )
        assert result.returncode == 0
        assert "uptime monitoring" in result.stdout.lower()

    def test_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            assert os.path.exists(os.path.join(tmp, "testproj", "echo.json"))

    def test_add_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            # Init
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            # Add
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            # List
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "list",
                 "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "example.com" in result.stdout

    def test_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--project", proj],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "remove",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            config = load_config(proj)
            assert config["urls"] == []

    def test_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--project", proj],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "status",
                 "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            # May be UP or DOWN depending on network — just check it ran
            assert "Checking" in result.stdout

    def test_no_command(self):
        result = subprocess.run(
            [sys.executable, os.path.join(ECHO_DIR, "echo.py")],
            capture_output=True, text=True, cwd=ECHO_DIR,
        )
        assert result.returncode == 2
        assert "usage:" in result.stderr.lower()
