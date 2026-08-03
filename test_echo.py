#!/usr/bin/env python3
"""Tests for Echo — paid web-based uptime monitoring."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

# Add parent to path for imports
ECHO_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ECHO_DIR)

from echo import (
    CheckResult, check_url, load_config, save_config,
    load_history, save_history, load_alerts, save_alerts,
    find_project_root, resolve_project_dir, is_in_maintenance,
    __version__,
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
        result = check_url("example.com", timeout=2)
        assert result.url.startswith("https://")
        assert "example.com" in result.url

    def test_bad_url(self):
        result = check_url("https://thissitedoesnotexist.xyz", timeout=5)
        assert result.status == "down"

    def test_timeout(self):
        """Test timeout with a slow server."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def accept_and_sleep():
            conn, _ = s.accept()
            time.sleep(10)
            conn.close()
        t = threading.Thread(target=accept_and_sleep, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=2)
        s.close()
        assert result.status == "down"

    def test_http_200_is_up(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def serve():
            conn, _ = s.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=5)
        s.close()
        assert result.status == "up"

    def test_http_404_is_down(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def serve():
            conn, _ = s.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.0 404 Not Found\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=5)
        s.close()
        assert result.status == "down"
        assert result.status_code == 404

    def test_http_500_is_down(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        def serve():
            conn, _ = s.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.0 500 Internal Server Error\r\nContent-Length: 0\r\n\r\n")
            conn.close()
        t = threading.Thread(target=serve, daemon=True)
        t.start()
        result = check_url(f"http://127.0.0.1:{port}/", timeout=5)
        s.close()
        assert result.status == "down"
        assert result.status_code == 500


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


# ── resolve_project_dir tests ──────────────────────────────────────────

class TestResolveProjectDir:
    def test_none_returns_find_project_root(self):
        """With no argument, resolve_project_dir walks up from cwd."""
        with tempfile.TemporaryDirectory() as tmp:
            orig = os.getcwd()
            try:
                os.chdir(tmp)
                # No echo.json exists, so it returns cwd
                result = resolve_project_dir(None)
                assert result == tmp
            finally:
                os.chdir(orig)

    def test_absolute_path(self):
        """An absolute path is used directly."""
        result = resolve_project_dir("/tmp")
        assert result == "/tmp"

    def test_relative_path(self):
        """A relative path is joined with cwd."""
        with tempfile.TemporaryDirectory() as tmp:
            orig = os.getcwd()
            try:
                os.chdir(tmp)
                os.makedirs("myproject")
                result = resolve_project_dir("myproject")
                assert result == os.path.join(tmp, "myproject")
            finally:
                os.chdir(orig)

    def test_project_with_echo_json(self):
        """A project directory with echo.json is found."""
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "myproject")
            os.makedirs(proj)
            save_config({"name": "test", "urls": []}, proj)
            result = resolve_project_dir(proj)
            assert result == proj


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

    def test_no_command(self):
        result = subprocess.run(
            [sys.executable, os.path.join(ECHO_DIR, "echo.py")],
            capture_output=True, text=True, cwd=ECHO_DIR,
        )
        assert result.returncode == 2
        assert "usage:" in result.stderr.lower()

    def test_init(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            assert os.path.exists(os.path.join(tmp, "testproj", "echo.json"))

    def test_init_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 2
            assert "already exists" in result.stderr

    def test_add_and_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0, f"stderr: {result.stderr}"
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "list",
                 "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "example.com" in result.stdout

    def test_add_duplicate(self):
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
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "Already monitoring" in result.stdout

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

    def test_remove_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "remove",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "Not monitoring" in result.stdout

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
            assert "Checking" in result.stdout

    def test_start_no_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "start",
                 "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 2
            assert "no urls configured" in result.stderr.lower()


class TestMaintenance:
    def test_is_in_maintenance_string_entry(self):
        config = {"urls": ["https://example.com"]}
        assert is_in_maintenance("https://example.com", config) is False

    def test_is_in_maintenance_dict_entry_no_flag(self):
        config = {"urls": [{"url": "https://example.com", "label": "Example"}]}
        assert is_in_maintenance("https://example.com", config) is False

    def test_is_in_maintenance_dict_entry_with_flag(self):
        config = {"urls": [{"url": "https://example.com", "label": "Example", "maintenance": True}]}
        assert is_in_maintenance("https://example.com", config) is True

    def test_is_in_maintenance_not_found(self):
        config = {"urls": [{"url": "https://other.com", "maintenance": True}]}
        assert is_in_maintenance("https://example.com", config) is False

    def test_maintenance_cli_toggle(self):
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
            # Toggle maintenance on
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "maintenance",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0
            assert "enabled" in result.stdout
            config = load_config(proj)
            assert config["urls"][0]["maintenance"] is True

            # Toggle maintenance off
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "maintenance",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "disabled" in result.stdout
            config = load_config(proj)
            assert config["urls"][0]["maintenance"] is False

    def test_maintenance_nonexistent_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "maintenance",
                 "https://example.com", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert "Not monitoring" in result.stdout


class TestConfigCommand:
    def test_config_shows_project_info(self):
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
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "config",
                 "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0
            assert "testproj" in result.stdout
            assert "example.com" in result.stdout


class TestAddWithLabel:
    def test_add_with_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "testproj")
            os.makedirs(proj)
            subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj"],
                capture_output=True, cwd=tmp,
            )
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "add",
                 "https://example.com", "--label", "My Site", "--project", proj],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0
            config = load_config(proj)
            assert config["urls"][0]["url"] == "https://example.com"
            assert config["urls"][0]["label"] == "My Site"


class TestInitWithWebhook:
    def test_init_with_webhook(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, os.path.join(ECHO_DIR, "echo.py"), "init", "testproj",
                 "--webhook", "https://hooks.example.com/alert"],
                capture_output=True, text=True, cwd=tmp,
            )
            assert result.returncode == 0
            config = load_config(os.path.join(tmp, "testproj"))
            assert config["webhook"] == "https://hooks.example.com/alert"


class TestSparkline:
    def test_build_sparkline_empty(self):
        from echo import _build_sparkline
        assert _build_sparkline([]) == ""

    def test_build_sparkline_single(self):
        from echo import _build_sparkline
        assert _build_sparkline([{"status": "up", "response_time_ms": 50}]) == ""

    def test_build_sparkline_multiple(self):
        from echo import _build_sparkline
        entries = [{"status": "up", "response_time_ms": i * 10} for i in range(10)]
        result = _build_sparkline(entries)
        assert "svg" in result
        assert "polyline" in result
