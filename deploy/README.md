# Running Kosha on a server

Kosha runs as two containers, the app and its own Postgres 18, behind nginx on the host. A public demo is a second copy of the same setup in another folder. [Without Docker](#without-docker) at the end has the systemd setup.

## 1. Start it

Each instance lives in its own folder. Compose names the containers and volumes after the folder, so `kosha` gets `kosha_pgdata`, `kosha_media` and `kosha_traces`, and `kosha-demo` gets its own three.

```sh
git clone https://github.com/sreenivasanac/kosha-knowledge-library ~/apps/kosha
cd ~/apps/kosha
sed "s/^KOSHA_SECRET_KEY=$/KOSHA_SECRET_KEY=$(openssl rand -hex 32)/" .env.example > .env
chmod 600 .env
```

Then edit `.env`:

| Variable | Value on a server |
|---|---|
| `KOSHA_PORT` | The port on the host, `8050` in the nginx example. It is open to this machine only. |
| `KOSHA_COOKIE_SECURE` | `true`, because visitors come over HTTPS |
| `KOSHA_ADMIN_EMAIL`, `KOSHA_ADMIN_PASSWORD` | Set both before the address is public. Otherwise the first person to open it creates the admin account. |
| `KOSHA_VERSION` | Optional: a release such as `0.1.0`, or `edge` for the newest commit on `main`. The default is `latest`, the newest release. |

```sh
docker compose up -d --wait      # returns when both containers are healthy
```

Compose pulls the image from `ghcr.io/sreenivasanac/kosha-knowledge-library`, and builds it from the folder when it cannot. `docker compose up -d --build` builds in any case.

## 2. nginx and the certificate

[nginx-kosha.conf](nginx-kosha.conf) is a complete site for port 8050. Change the domain, get the certificate with certbot before you enable the 443 block, then:

```sh
sudo cp deploy/nginx-kosha.conf /etc/nginx/sites-available/kosha.conf
sudo ln -s /etc/nginx/sites-available/kosha.conf /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

The app sees nginx at an address of Docker's network, not at `127.0.0.1`. `docker-compose.yml` therefore sets `KOSHA_TRUSTED_PROXIES` to the private networks, and the app takes the visitor's address and `https` from nginx's headers. Two rules keep that safe:

- Leave the port bound to `127.0.0.1`. If you open it to a network, set `KOSHA_TRUSTED_PROXIES` in `.env` to your proxy's address only.
- Keep `X-Forwarded-For $remote_addr` in nginx. `$proxy_add_x_forwarded_for` would pass on what the visitor wrote there.

To check it, send a request with a made-up address and read it back in the log:

```sh
curl -s -o /dev/null -H 'X-Forwarded-For: 203.0.113.9' http://127.0.0.1:8050/api/public-config
docker compose logs --tail 5 app      # must show 203.0.113.9, not 172.x
```

An invite link made in Settings → Admin must begin with `https://`.

## 3. A public demo beside it

Clone into `~/apps/kosha-demo` with its own `.env`: another `KOSHA_SECRET_KEY`, `KOSHA_PORT=8051`, and the demo variables. [docs/DEMO.md](../docs/DEMO.md) has them, the seed bundle and the nightly reset. For nginx, copy the site under another name, domain, port and rate-limit zone:

```sh
sed -e 's/kosha\.pragnyalabs\.com/demo.example.com/g' -e 's/8050/8051/g' -e 's/zone=kosha/zone=kosha_demo/g' \
  deploy/nginx-kosha.conf | sudo tee /etc/nginx/sites-available/kosha-demo.conf
```

## 4. Back up and restore

A backup is three files: the database, the stored files, and `.env`. Without the `KOSHA_SECRET_KEY` in `.env`, API keys saved in the app cannot be read again. Stop the app first so nothing is written or deleted between the dump and the file archive:

```sh
cd ~/apps/kosha && mkdir -p ~/backups && chmod 700 ~/backups
docker compose stop app
docker compose exec -T db pg_dump -U kosha -Fc kosha > ~/backups/kosha_$(date +%F).dump
docker compose run --rm --no-deps -T app tar -C /data -czf - media traces > ~/backups/kosha_files_$(date +%F).tgz
cp .env ~/backups/kosha_env_$(date +%F)
docker compose start app
```

Copy them to another machine. Media in an S3 bucket is not in the second file; back up the bucket itself.

To restore, use a folder with `docker-compose.yml`, the saved `.env` and no volumes yet. Start the database alone, so that the app does not create its tables first:

```sh
docker compose up -d --wait db
docker compose exec -T db pg_restore -U kosha -d kosha --no-owner --exit-on-error < ~/backups/kosha_2027-01-10.dump
docker compose exec -T db psql -U kosha -d kosha -c 'ANALYZE'      # searches are slow without it
docker compose run --rm --no-deps -T app tar -C /data -xzf - < ~/backups/kosha_files_2027-01-10.tgz
docker compose up -d --wait
```

To restore over an existing instance, take a fresh backup, then `docker compose down` and `docker volume rm <folder>_pgdata` before these commands (`docker volume ls` shows the exact name).

## 5. Upgrade

```sh
cd ~/apps/kosha && mkdir -p ~/backups && chmod 700 ~/backups
docker compose exec -T db pg_dump -U kosha -Fc kosha > ~/backups/kosha_before_upgrade.dump
git pull
docker compose pull && docker compose up -d --wait      # or, from source: docker compose up -d --build --wait
```

`docker compose pull` fails while no release has been published; build from source until then.

The app updates its schema when it starts. Going back to an older version means restoring the dump, because a schema change may have no way back; then set `KOSHA_VERSION` to the old release.

When the Postgres image brings a newer pgvector, the database keeps the old version of the extension until you run:

```sh
docker compose exec -T db psql -U kosha -d kosha -c 'ALTER EXTENSION vector UPDATE'
```

## 6. From Postgres 17 to 18

Postgres 18 cannot read the files of Postgres 17, so the data moves through a dump. Kosha is offline from the dump until the end. The dumps below go to `~/backups`:

```sh
mkdir -p ~/backups && chmod 700 ~/backups
```

### An earlier Compose setup

Older versions of `docker-compose.yml` named the project `kosha` whatever the folder was called. If your folder has another name, add this to `.env` first. Without it Compose makes new, empty volumes and Kosha shows the setup screen; your data is still in `kosha_pgdata`. If that has already happened, run `docker compose down` before you add the line.

```sh
echo "COMPOSE_PROJECT_NAME=kosha" >> .env
```

If you already pulled the new version, the database container stops with this message. It leaves the old data as it was:

```
Counter to that, there appears to be PostgreSQL data in:
  /var/lib/postgresql
```

Dump the old volume with a Postgres 17 container:

```sh
docker compose down
docker run -d --name kosha-pg17 -v kosha_pgdata:/var/lib/postgresql/data pgvector/pgvector:pg17
docker exec kosha-pg17 pg_isready -U kosha      # repeat until it says "accepting connections"
docker exec kosha-pg17 pg_dump -U kosha -Fc --no-owner --no-privileges kosha > ~/backups/kosha_pg17.dump
```

Check the dump before you remove anything. This prints the number of tables in it, 37 at the time of writing:

```sh
ls -l ~/backups/kosha_pg17.dump
docker exec -i kosha-pg17 pg_restore --list < ~/backups/kosha_pg17.dump | grep -c 'TABLE DATA'
```

Copy the dump to another machine, then replace the volume and load it:

```sh
docker stop kosha-pg17 && docker rm kosha-pg17
docker volume rm kosha_pgdata
docker compose up -d --wait db
docker compose exec -T db pg_restore -U kosha -d kosha --no-owner --exit-on-error < ~/backups/kosha_pg17.dump
docker compose exec -T db psql -U kosha -d kosha -c 'REINDEX DATABASE kosha' -c 'ANALYZE'
docker compose up -d --wait
```

`ANALYZE` matters for speed: a restored database has no statistics until it runs. `pg_restore` already builds every index new; `REINDEX` makes sure that none depends on the sorting rules of an older system.

### From systemd, or any other Postgres 17

1. Set up the new folder as in step 1, with the `KOSHA_SECRET_KEY` of the old instance, and do not start it yet.
2. Stop the old app: `sudo systemctl stop kosha`.
3. Dump the old database. With Postgres in a container named `kosha-db`:

   ```sh
   docker exec kosha-db pg_dump -U kosha -Fc --no-owner --no-privileges kosha > ~/backups/kosha_pg17.dump
   ```

4. In the new folder, load it with the last block above, from `docker compose up -d --wait db` on.
5. Copy the media in. `tar` runs as the container's own user (uid 1000), so the files belong to it:

   ```sh
   tar -C /path/to/old/media -czf - . | docker compose exec -T app tar -C /data/media -xzf -
   ```

   If you copy into the volume another way, run `chown -R 1000:1000` on the files.
6. See whether an admin saved a media folder in the app. A path of the old server does not exist in the container:

   ```sh
   docker compose exec -T db psql -U kosha -d kosha -c "SELECT value->>'local_dir' FROM instance_settings WHERE key = 'storage'"
   ```

   If this prints a path other than `/data/media`, set the folder to `/data/media` in Settings → Admin → Storage.
7. Point nginx at the new port, run the two checks of step 2, open a few posts with pictures and search for something. Keep the old service and its database until you are satisfied.

## Without Docker

The app runs as a systemd service. It needs Postgres 18 with `vector`, `pg_trgm` and `ltree`; this starts one on port 5545:

```sh
docker run -d --name kosha-db --restart unless-stopped -e POSTGRES_USER=kosha -e POSTGRES_PASSWORD=... -e POSTGRES_DB=kosha \
  -p 127.0.0.1:5545:5432 -v ~/apps/kosha/pgdata:/var/lib/postgresql pgvector/pgvector:pg18
```

1. Code: from the repo, `git ls-files -z | rsync -az --from0 --files-from=- ./ server:apps/kosha/`, then build the web app locally (`cd web && pnpm build`) and `rsync -az web/dist/ server:apps/kosha/web/dist/`.
2. `.env` in `~/apps/kosha/` on the server (mode 600): the variables listed in `backend/README.md`, with `KOSHA_COOKIE_SECURE=true` and `KOSHA_DEV=false`. Leave `KOSHA_TRUSTED_PROXIES` out: nginx reaches the app from `127.0.0.1`, the default.
3. `cd ~/apps/kosha/backend && uv sync --no-dev && uv run kosha migrate && uv run kosha create-admin`
4. `kosha.service` to `/etc/systemd/system/`, then `sudo systemctl daemon-reload && sudo systemctl enable --now kosha.service`. nginx as in step 2.

## Publishing the image (maintainer)

[docker.yml](../.github/workflows/docker.yml) builds the image for `linux/amd64` and `linux/arm64`. A pull request only builds, a push to `main` publishes `edge`, and a tag such as `v0.1.0` publishes `0.1.0`, `0.1` and `latest`. After the first publish:

- Open the package's settings on GitHub and set its visibility to public if it is private.
- Check that anyone can pull it: `docker logout ghcr.io && docker pull ghcr.io/sreenivasanac/kosha-knowledge-library:edge`, then the same with `latest` after the first tag.
