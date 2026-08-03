# Echo

Paid web-based uptime monitoring. Monitor your websites, get alerted when they go down, and show a beautiful status page to your customers. Zero external dependencies.

```bash
echo init myproject
echo add example.com --label "My Site"
echo start --project myproject --port 8080
echo status
echo maintenance example.com  # Toggle maintenance mode
echo config                   # Show project configuration
```

## Features

- **Web dashboard** — beautiful dark-mode status page with live auto-refresh
- **24h sparkline** — inline SVG response time trend for each URL
- **Maintenance mode** — silence alerts for planned downtime (`echo maintenance <url>`)
- **Email alerts** — SMTP-based downtime notifications (configured at `init`)
- **Webhook alerts** — POST JSON payloads to any URL on status change
- **Labels** — friendly names for URLs (`echo add example.com --label "My Site"`)
- **Config command** — view full project configuration at a glance
- **JSON API** — `/api/status`, `/api/alerts`, `/api/history` endpoints
- **Multi-location** — check from multiple locations (configurable)

## Commands

| Command | Description |
|---------|-------------|
| `init` | Create a new Echo project |
| `add` | Add a URL to monitor (supports `--label`) |
| `remove` | Remove a URL from monitoring |
| `list` | List all monitored URLs |
| `start` | Start the web dashboard + background checker |
| `status` | Check current status of all URLs |
| `maintenance` | Toggle maintenance mode for a URL |
| `config` | Show project configuration |

## Quick Start

```bash
# Create a project
echo init myproject

# Add URLs to monitor
echo add https://example.com --project myproject
echo add https://example.com/about --label "About Page" --project myproject

# Start the dashboard
echo start --project myproject --port 8080

# Open http://localhost:8080 in your browser
```

## Email Alerts

Configure email alerts at init time:

```bash
echo init myproject \
  --email-to alerts@example.com \
  --smtp-host smtp.gmail.com \
  --smtp-port 587 \
  --smtp-tls \
  --smtp-user your@gmail.com \
  --smtp-pass "app-password"
```

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `/status` | HTML status page |
| `/api/status` | JSON status of all URLs |
| `/api/alerts` | Recent alerts (last 20) |
| `/api/history` | Full check history |

## License

MIT
