# Running Dagda on the live VM

coeus stays the dev box (`restart.sh`, `runserver`, plain http on the home network).
The live VM runs Dagda with gunicorn and systemd, and Pangolin publishes it as
`https://dagda.paperfox.uk`.

## 1. Install

On a fresh Debian or Ubuntu VM, as root:

```bash
apt install -y git curl postgresql
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
git clone https://github.com/paperfoxy/dagda /opt/dagda
cd /opt/dagda
bash deploy/install.sh          # first run makes .env from deploy/live.env.example and stops
nano .env                       # set DAGDA_SECRET_KEY (and anything else that differs)
bash deploy/install.sh          # installs, migrates, starts dagda-web and dagda-worker
sudo -u dagda .venv/bin/python manage.py createsuperuser
```

Make a secret key with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

What it sets up:

| Piece | Where |
| --- | --- |
| Code and `.env` | `/opt/dagda` (owned by the `dagda` user; `.env` is readable by it only) |
| Database | PostgreSQL database `dagda`, role `dagda` (local socket, no password) |
| Web | `dagda-web.service`: gunicorn on port 8000, 2 workers |
| Worker | `dagda-worker.service`: brigit jobs, alert checks, ntfy pushes |
| Alerts timer | `dagda-alerts.timer`: runs the alert checks every 5 minutes when the worker is down |

The live VM starts with a fresh database; coeus and the demo database stay on SQLite
(they don't set `DAGDA_DATABASE_URL`).

Back up the database with:

```bash
sudo -u dagda pg_dump -Fc dagda > dagda-$(date +%F).dump
# restore into an empty database: sudo -u dagda pg_restore -d dagda dagda-YYYY-MM-DD.dump
```

## 2. Update

```bash
cd /opt/dagda && sudo bash deploy/update.sh
```

It pulls main, syncs packages, migrates, collects static files and restarts both services.
Logs: `journalctl -u dagda-web -u dagda-worker -f`.

## 3. Pangolin

In Pangolin, add a resource:

1. **Resource:** HTTP, domain `dagda.paperfox.uk`, target `http://<vm address>:8000`
   through your Newt site.
2. **Authentication:** turn on Pangolin's sign-in (SSO) for the resource. Dagda's own login
   sits behind it, so the site needs both.
3. **Rules** tab: turn on rules and add one rule:

   | Action | Match | Value |
   | --- | --- | --- |
   | Bypass Auth | Path | `api/*` |

   That lets devices reach `/api/...` with only their token. Everything else still needs
   Pangolin's sign-in. Keep Pangolin at 1.21.0 or later: older versions could be tricked
   past path rules with encoded slashes.

Newt runs on its own small VM (esus), so Dagda's port 8000 should take connections from
esus only. Put esus's address in `.env` as `DAGDA_PROXY_IPS=<esus address>` (forwarded
headers from anywhere else are then ignored), and firewall the port, e.g. with ufw:

```bash
ufw allow from <esus address> to any port 8000 proto tcp
ufw deny 8000/tcp
```

Pangolin ends HTTPS and sends `X-Forwarded-Proto: https`. With `DAGDA_PUBLIC_URL` set, Dagda
trusts that header, adds the host to `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`, and marks
cookies Secure. Check **Settings → Outside access** from your phone over Pangolin: every
lamp should be green, and "This visit" should say HTTPS.

## 4. Devices and alerts

- **Settings → Devices** makes a token per device. Test one with:

  ```bash
  curl -H "Authorization: Bearer dgd_..." https://dagda.paperfox.uk/api/
  curl -H "Authorization: Bearer dgd_..." -H "Content-Type: application/json" \
       -d '{"text": "ran 5 km in 27 minutes"}' https://dagda.paperfox.uk/api/entries
  ```

- **Settings → Alerts** shows the ntfy server from `.env` and has a **Send a test** key.
  Subscribe to the `dagda` topic in the ntfy app on your phone.
