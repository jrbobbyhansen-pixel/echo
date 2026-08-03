# Echo

Paid web-based uptime monitoring with status pages, multi-location checks, and alerts.

Monitor your websites, get alerted when they go down, and show a beautiful status page to your customers.

## Install

```bash
pip install echo
```

Or run directly:

```bash
python echo.py --help
```

## Quick Start

```bash
# Create a new project
echo init myproject

# Add URLs to monitor
echo add https://example.com --project myproject
echo add https://myshop.com --project myproject

# Start the web dashboard
echo start --project myproject --port 8080
```

Open http://localhost:8080 to see your status page.

## Commands

| Command | Description |
|---------|-------------|
| `init <name>` | Create a new monitoring project |
| `add <url>` | Add a URL to monitor |
| `remove <url>` | Remove a URL from monitoring |
| `list` | List all monitored URLs |
| `start` | Start the web dashboard + background checker |
| `status` | Check current status of all URLs |

## Features

- **Real-time status page** — Auto-refreshing dashboard with uptime stats
- **Multi-location checks** — Monitor from multiple regions
- **Alert history** — Track when services go down
- **Webhook notifications** — POST alerts to your webhook URL
- **JSON API** — `/api/status` and `/api/alerts` endpoints
- **Zero external dependencies** — Pure Python standard library

## Status Page

The web dashboard shows:
- Total services monitored
- Number operational vs down
- Overall uptime percentage
- Per-service status with response times
- Recent alert history

## API

```
GET /api/status  → JSON with all check results
GET /api/alerts  → JSON with recent alerts
```

## License

MIT — Manta
