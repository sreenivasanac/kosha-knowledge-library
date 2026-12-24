# Running a public demo

A demo is a **separate Kosha instance with its own database**, filled from a seed bundle that you export from a real
library and reset to that bundle every night. Visitors sign in with one published account and can do everything that
is free and reversible. It never shares a database, a media folder or a `.env` with your own instance.

What a demo allows and refuses is listed in `backend/README.md` ("Demo mode"); the rules are in `backend/kosha/demo.py`.

## 1. Build the bundle (on your own instance)

Choose the categories whose items may be public. Only saved, unarchived items filed in one of them, or beneath it,
are exported, newest first, up to `--limit`.

```sh
cd backend
# One suggested search per line, about 40 of them. The demo can rank only these by meaning.
cat > /tmp/demo-queries.txt <<'EOF'
retrieval augmented generation
how to evaluate a search pipeline
robot arm inverse kinematics
EOF

uv run kosha demo-export --from-user you@example.com \
  --categories "AI/RAG,Robotics" --limit 300 \
  --out ~/kosha-demo-bundle --queries /tmp/demo-queries.txt
```

With Docker, run the same command in a container and mount the two paths. `--user` makes the bundle yours:

```sh
mkdir -p ~/kosha-demo-bundle
docker compose run --rm --no-deps --user "$(id -u):$(id -g)" \
  -v ~/kosha-demo-bundle:/data/out -v /tmp/demo-queries.txt:/data/queries.txt:ro \
  app kosha demo-export --from-user you@example.com --categories "AI/RAG,Robotics" --limit 300 \
  --out /data/out --queries /data/queries.txt
```

The command prints a summary (also saved as `SUMMARY.txt` in the bundle): totals, items per category and items per author.
**Read it before you publish anything.** Open `bundle.json` if you want to check single items.

| In the bundle | Not in the bundle |
|---|---|
| The selected items: text, author, dates, counts, summary | Notes, stars, read state, archive state |
| The posts they quote or answer (context items) | Raw captured payloads, captures |
| Their media rows, and the stored media files (`media/`) | Jev answers, spend, settings, API keys, tokens |
| Their links and embeddings | Lists, saved views, result sets, search history |
| The categories inside the chosen subtrees, with the parents that lead to them | Every other category, those that are not approved, and your facets, rulings and questions |
| The vectors of the suggested searches (`--queries`) | Source folders |

- `--queries` calls Voyage once for all lines (a fraction of a cent, recorded in your spend). Without it, or without
  a Voyage key, the bundle has no query vectors and the demo searches by keyword only.
- A quoted post that is itself one of your saved items but is not in the selection is left out; the item that quotes
  it shows the quote as missing.
- So that visitors can try everything, the bundle also gets things made up for the demo: two facets, some posts left
  without a category (five of them without facets too: those are in Uncategorized, each with its three nearest
  categories), one trial run and three questions.
- Exporting changes nothing in your library and publishes nothing. The bundle is a folder; you copy it yourself.

## 2. Set up the demo instance

The demo is a second folder with the same `docker-compose.yml`. Compose names the volumes after the folder, so the demo has
its own Postgres and media. nginx and the certificate are in [deploy/README.md](../deploy/README.md).

```sh
git clone https://github.com/sreenivasanac/kosha-knowledge-library ~/apps/kosha-demo
cd ~/apps/kosha-demo
```

```sh
# ~/apps/kosha-demo/.env  (mode 600)
KOSHA_SECRET_KEY=<openssl rand -hex 32>          # not the key of your own instance
KOSHA_PORT=8051
KOSHA_COOKIE_SECURE=true
KOSHA_DEMO=true
KOSHA_DEMO_EMAIL=demo@example.com
KOSHA_DEMO_PASSWORD=<any password; it is shown on the sign-in page>
# No VOYAGE_API_KEY, FASTINO_API_KEY or OPENAI_API_KEY, and no KOSHA_ADMIN_* or KOSHA_API_TOKEN.
```

Copy the bundle to `~/apps/kosha-demo/bundle` on the server (`rsync -az ~/kosha-demo-bundle/ server:apps/kosha-demo/bundle/`).
The container reads it as uid 1000, so the files must be readable by others (`chmod -R a+rX bundle`). Then:

```sh
docker compose up -d --wait             # creates the schema
docker compose run --rm --no-deps -v ~/apps/kosha-demo/bundle:/data/bundle:ro app \
  kosha demo-load /data/bundle          # creates the demo user and loads the bundle; needs an empty database
```

Without Docker: `uv run kosha migrate`, `uv run kosha demo-load ../bundle` and `uv run kosha serve --port 8051` in `backend/`,
with `DATABASE_URL` and `KOSHA_MEDIA_DIR` in the `.env` as well.

`demo-load` and `demo-reset` refuse to run unless `KOSHA_DEMO=true`, so neither can touch a normal instance by
mistake. `demo-reset` also refuses a database that has any account besides `KOSHA_DEMO_EMAIL`, in case the variable is set
on a real library. To change the demo's email, empty the database and run `demo-load` again. Leave the API keys out of the demo's `.env`: the server refuses every paid action anyway, and a key that is
not there cannot be spent.

On your own instance, set `KOSHA_DEMO_URL=https://demo.example.com` (and `KOSHA_LANDING=true` if you want the
landing page) so the web app can link to the demo.

## 3. Reset every night

`kosha demo-reset <dir>` empties every table and loads the bundle again in one transaction, so a visitor sees the old
state or the new one, never half of each. The demo user's password hash is kept, so people who are signed in stay
signed in. If another transaction holds the tables for more than 30 seconds the reset gives up and exits with an
error; the next run tries again.

```ini
# /etc/systemd/system/kosha-demo-reset.service
[Unit]
Description=Reset the Kosha demo to its seed bundle

[Service]
Type=oneshot
User=agent
ExecStart=/usr/bin/docker compose -f /home/agent/apps/kosha-demo/docker-compose.yml run --rm --no-deps -T -v /home/agent/apps/kosha-demo/bundle:/data/bundle:ro app kosha demo-reset /data/bundle
```

Write the paths out in full (systemd does not expand `~`). The user must be allowed to use Docker. Without Docker, use
`WorkingDirectory=…/kosha-demo/backend` and `ExecStart=/home/agent/.local/bin/uv run --no-sync kosha demo-reset ../bundle`.

```ini
# /etc/systemd/system/kosha-demo-reset.timer
[Unit]
Description=Nightly reset of the Kosha demo

[Timer]
OnCalendar=*-*-* 03:30:00 UTC
Persistent=true

[Install]
WantedBy=timers.target
```

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now kosha-demo-reset.timer
systemctl list-timers kosha-demo-reset.timer     # when it runs next
journalctl -u kosha-demo-reset.service -n 20     # what the last run printed
```

To publish a new selection, export again, copy the bundle over the old one and run `kosha demo-reset` once.

### A bundle from before categories

A bundle made when Kosha had tags is version 1, and the current server refuses it. Convert it once, into a new folder,
before you deploy the new version to the demo:

```sh
mkdir -p ~/kosha-demo-bundle-v2
docker compose run --rm --no-deps --user "$(id -u):$(id -g)" \
  -v ~/kosha-demo-bundle:/data/in:ro -v ~/kosha-demo-bundle-v2:/data/out app kosha demo-convert /data/in /data/out
# without Docker: uv run kosha demo-convert ~/kosha-demo-bundle ~/kosha-demo-bundle-v2
```

It calls no model and costs nothing. Copy the new folder over the old one, start the new version (it updates the
schema) and run `demo-reset` as above.

## 4. Limits to know

- **Write limit.** The server allows 60 changing requests a minute per client address (`DEMO_WRITES_PER_MINUTE`),
  counted in memory per process. Add one in nginx too:

  ```nginx
  # http { }
  limit_req_zone $binary_remote_addr zone=kosha_demo:10m rate=60r/m;
  # server { } of the demo
  location /api/ {
      limit_req zone=kosha_demo burst=30 nodelay;
      proxy_set_header X-Forwarded-For $remote_addr;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_pass http://127.0.0.1:8051;
  }
  ```

- **Search by meaning** works for the suggested searches only (matched without regard to case). Any other text is
  answered by keyword search, and the response says so (`notice: "demo_keyword_only"`). "More like this"
  (`similar:<id>`) and `groups` use the stored item embeddings and work for every item.
- **Everyone shares one account**, so visitors see each other's categories, notes and lists until the next reset. Do not
  put anything in the demo that should not be public, and expect visitors to write anything into notes and category names.
- **Media files** are copied into `demo/` inside the demo's media storage. Visitors cannot delete items, so the
  files are never removed; a reset copies them again over the same names.
- A demo has no admin account. To change instance settings, change the `.env` and restart.
