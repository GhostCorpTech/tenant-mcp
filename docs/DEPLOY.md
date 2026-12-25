# Deploying the demo

One server with Docker. Only the `web` container is published, on loopback. The MCP endpoint, the
authorization server and the database stay inside the compose network.

![The agent has created reminders, the records it touched come first](media/agent-light.png)

## Needs

| | |
|---|---|
| Memory | about 420 MB in use when idle, 1.5 GB if every container reaches its limit |
| CPU | 1 core is enough for a demo; the limits add up to 4.5 |
| Disk | about 1 GB of images, plus the database (a workspace is about 200 rows and lives 24 hours) |
| Outgoing | HTTPS to the model endpoint |

Every container has CPU and memory limits and rotated logs.

## First start

```bash
cp .env.example .env
```

Fill in `.env`. Generate each password and secret with `openssl rand -hex 24`. `DEMO_PORT` is the
port on `127.0.0.1` that the outer proxy connects to. `LLM_PRICES_USD` must hold current prices: the
daily ceiling is computed from them.

```bash
docker compose -f docker-compose.demo.yml up -d --build --wait
```

```bash
docker compose -f docker-compose.demo.yml exec api tenant-mcp keys create --label "who it is for"
```

The last command prints a key and a link with the key in the URL fragment. The key is shown once.

## Outer proxy

TLS ends at the outer proxy. For nginx:

```nginx
location / {
    proxy_pass http://127.0.0.1:<DEMO_PORT>;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $remote_addr;
    # Server-sent events: the agent's steps have to arrive one by one.
    proxy_buffering off;
    proxy_read_timeout 300s;
    client_max_body_size 16k;
}
```

- Do not strip the `Authorization` header: it carries the access key.
- Set `X-Forwarded-For` from `$remote_addr` as above. The lockout for wrong keys works per address,
  and the inner nginx believes the header only from private networks.

## Keys and limits

```bash
docker compose -f docker-compose.demo.yml exec api tenant-mcp keys list
```

`keys revoke <id>` and `keys extend <id> --days 30` do what they say.

| Variable | Default | |
|---|---|---|
| `DEMO_DAILY_BUDGET_USD` | 1 | No new runs start above this. Runs already going finish, so the overshoot is at most four runs |
| `DEMO_KEY_DAILY_RUNS` | 20 | Per key; a comparison takes two |
| `DEMO_SERVER_DAILY_RUNS` | 200 | All keys together |
| `DEMO_KEY_DAYS` | 30 | Lifetime of a new key |

The model is called only when a visitor presses Run. The one background job deletes expired
workspaces and calls no model.

## Update

```bash
git pull
```

```bash
docker compose -f docker-compose.demo.yml up -d --build --wait
```

Migrations run by themselves before the servers start.

## Backup

Workspaces are temporary, so the only thing worth keeping is the access keys:

```bash
docker compose -f docker-compose.demo.yml exec -T postgres pg_dump -U postgres -n demo postgres > demo-keys.sql
```

## Secrets

- To rotate `REQUEST_STATE_KEYS` without breaking open confirmations, list the new key second
  (`old,new`), restart, then swap them, restart, and drop the old one after ten minutes.
- Changing a database password in `.env` takes effect after `up -d`: `migrate` sets it on the role.
  The exception is `POSTGRES_PASSWORD`, which Postgres reads only when the volume is created.
- Logs hold run statistics and diagnostic codes, never the visitor's text.
