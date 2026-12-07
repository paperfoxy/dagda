# Running Dagda on the live VM

coeus stays the dev box (`restart.sh`, `runserver`, plain http on the home network).
The live VM runs Dagda with gunicorn and systemd, and Pangolin publishes it as
`https://dagda.paperfox.uk`.

## 1. Install

On a fresh Debian or Ubuntu VM, as root:

```bash
apt install -y git curl postgresql
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
git clone -b live <repo url> /opt/dagda   # as root: see 5 for the deploy key
cd /opt/dagda
bash deploy/install.sh          # first run makes .env from deploy/live.env.example and stops
# edit /opt/dagda/.env: set DAGDA_SECRET_KEY (and anything else that differs)
bash deploy/install.sh          # installs, migrates, starts everything
sudo -u dagda .venv/bin/python manage.py createsuperuser
```

Make a secret key with:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

What it sets up:

| Piece | Where |
| --- | --- |
| Code | `/opt/dagda`, owned by root. The `dagda` user owns only `.venv`, `staticfiles`, `.cache` and `.local` (what `uv` and `collectstatic` write), so the app can't change code that root later runs |
| `.env` | `/opt/dagda/.env`, root-owned, readable by the `dagda` group |
| Database | PostgreSQL database `dagda`, role `dagda` (local socket, no password) |
| Web | `dagda-web.service`: gunicorn on port 8000, 2 workers |
| Worker | `dagda-worker.service`: brigit jobs, alert checks, ntfy pushes |
| Alerts timer | `dagda-alerts.timer`: runs the alert checks every 5 minutes when the worker is down |
| Deploy webhook | `dagda-hook.service` (port 9000, user `dagda-hook`), `dagda-deploy.path` and `dagda-deploy.service` (root): see 5 |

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

It pulls the `live` branch (as root, so with root's deploy key), syncs packages, migrates,
collects static files and restarts the services. A push to `live` does the same by itself
once the webhook in 5 is set up. Logs: `journalctl -u dagda-web -u dagda-worker -f`.

To deploy, move `live` up to the commit you want, e.g. from your own checkout:

```bash
git push origin main:live
```

`live` only moves forward: update.sh pulls with `--ff-only`, so a rewritten `live` stops
the deploy instead of throwing away anything.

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

## 5. Auto-deploy from `live`

A push to `live` makes Gitea call a small webhook on morrigan, which pulls and restarts.
It works like coeus's PHP puller (a tiny systemd service that pulls on a webhook), with
these differences:

- **Signed, not a token.** Gitea signs each delivery with the secret (HMAC-SHA256), so the
  secret never travels and a captured delivery can't be altered. A delivery without a
  valid signature gets a 403. GitHub's `X-Hub-Signature-256` is accepted too.
- **Only `live`.** Pushes to any other branch, tags and other events are ignored.
- **The listener can't deploy by itself.** `dagda-hook` (`deploy/webhook.py`, standard
  library only) runs as its own locked-down user, `dagda-hook`, and all it can do is touch
  `/var/lib/dagda-hook/trigger`. `dagda-deploy.path` sees that and starts
  `dagda-deploy.service`, which runs `deploy/deploy.sh` as root: git with root's deploy
  key, then update.sh. Neither the listener nor the `dagda` app user ever sees the key or
  runs git.
- **Pushes during a deploy aren't lost.** If the trigger changes while a deploy runs, it
  goes again once it finishes.
- **A failed deploy pings ntfy**, using `NTFY_URL` and `NTFY_TOPIC` from `.env`. A good
  one stays quiet.

### Set it up

1. **Deploy key (root).** Make a key for root and add its public half to the Gitea repo as
   a read-only deploy key, then point the checkout at Gitea over SSH:

   ```bash
   sudo ssh-keygen -t ed25519 -N "" -f /root/.ssh/dagda_deploy
   sudo cat /root/.ssh/dagda_deploy.pub      # Gitea: repo Settings → Deploy keys, read-only
   ```

   Add this to `/root/.ssh/config` (port 22 inside Gitea's container is usually published
   as another port, e.g. 2222):

   ```
   Host git.paperfox.uk
       User git
       Port <gitea ssh port>
       IdentityFile /root/.ssh/dagda_deploy
       IdentitiesOnly yes
   ```

   ```bash
   cd /opt/dagda
   sudo git remote set-url origin git@git.paperfox.uk:ben/dagda.git
   sudo git fetch origin live                # accept the host key once; must work as root
   ```

2. **Run install.sh again** (`cd /opt/dagda && sudo bash deploy/install.sh`). On an existing
   VM this hands the code to root, makes `/etc/dagda-deploy.env` with a random secret
   (it prints it), and starts `dagda-hook` and `dagda-deploy.path`. To see the secret
   later: `sudo grep SECRET /etc/dagda-deploy.env`.

3. **Firewall.** Port 9000 should only take connections from the machine running Gitea's
   Docker (deliveries come from the Docker host's address):

   ```bash
   ufw allow from <gitea host address> to any port 9000 proto tcp
   ufw deny 9000/tcp
   ```

   It isn't published through Pangolin: the hook only needs to be reachable on the LAN.

4. **Let Gitea call a LAN address.** Gitea refuses webhooks to private addresses unless
   told otherwise. In the container's settings add
   `GITEA__webhook__ALLOWED_HOST_LIST=private` (or the `[webhook]` section's
   `ALLOWED_HOST_LIST` in `app.ini`, which can also be just morrigan's address), then
   restart the container.

5. **Add the webhook** in Gitea: repo Settings → Webhooks → Add webhook → Gitea.

   | Field | Value |
   | --- | --- |
   | Target URL | `http://<morrigan address>:9000/hooks/deploy` |
   | HTTP method / content type | POST, `application/json` |
   | Secret | the value of `DAGDA_HOOK_SECRET` |
   | Trigger on | Push events |
   | Branch filter | `live` |

   Then **Test delivery**. Gitea's test sends a push of the default branch, so the hook
   answers 200 "ignored push to refs/heads/main": that shows the signature is right.
   A real push to `live` gets 202 and starts a deploy.

If the Gitea repo is a pull mirror of GitHub, Gitea sends the push webhook when the mirror
syncs, so a deploy can wait for the mirror interval (set it in the repo's Settings →
Mirror settings). coeus's `restart.sh` calls Gitea's mirror-sync API to skip that wait.

### Check it

```bash
systemctl status dagda-hook dagda-deploy.path
journalctl -u dagda-hook -u dagda-deploy -f     # deliveries, then the deploy's output
sudo systemctl start dagda-deploy               # deploy by hand, same as a push to live
```

Change `DAGDA_DEPLOY_BRANCH` or `DAGDA_HOOK_PORT` in `/etc/dagda-deploy.env`, then
`sudo systemctl restart dagda-hook`.
