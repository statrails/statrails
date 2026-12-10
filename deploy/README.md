# Deploying the public StatRails server

The hosted tier at `https://api.statrails.com` runs on the GCP VM `statrails-dev-1`
(project `statrails-dev`, us-central1-a, static IP 34.122.144.62, network tag
`statrails-server`). It is for **non-sensitive, public or synthetic data only**; collaborators
with sensitive data use local mode (see `docs/collaborators.md`).

Layout on the VM (from the first deployment): code at `/opt/statrails/statrails`, virtualenv at
`/opt/statrails/venv`, state (`accounts.db`, event log, runs) in `STATRAILS_HOME=/opt/statrails/home`,
all owned by the `statrails` system user.

```
internet ──443──▶ Caddy (TLS for api.statrails.com) ──▶ 127.0.0.1:8000 statrails server
                                                          /mcp       MCP, Google OAuth
                                                          /worker    worker WebSocket
                                                          /authorize /token /register /revoke
                                                          /oauth/google/callback
```

The server always binds `127.0.0.1`; only Caddy is reachable from outside.

Every gcloud command below needs `--account=aallen@statrails.com --project=statrails-dev`.

## Steps

Steps 1, 2, 3 and 5 change things outside the VM (public DNS, firewall, OAuth client). Do each
one deliberately, one at a time.

### 1. DNS record

In Cloudflare (statrails.com zone), add an **A record `api` → 34.122.144.62**, proxy status
**DNS only** (grey cloud), so Let's Encrypt reaches Caddy directly for the certificate.

Check: `nslookup api.statrails.com` returns 34.122.144.62.

### 2. Open 80 and 443

```bash
gcloud compute firewall-rules create statrails-https \
  --network=default --direction=INGRESS --action=ALLOW --rules=tcp:80,tcp:443 \
  --source-ranges=0.0.0.0/0 --target-tags=statrails-server \
  --account=aallen@statrails.com --project=statrails-dev
```

Port 8000 stays closed: there is no rule for it, and the server listens on 127.0.0.1 anyway.

### 3. SSH through IAP only

Add a rule that allows SSH only from Google's IAP range, then connect through IAP:

```bash
gcloud compute firewall-rules create statrails-ssh-iap \
  --network=default --direction=INGRESS --action=ALLOW --rules=tcp:22 \
  --source-ranges=35.235.240.0/20 --target-tags=statrails-server \
  --account=aallen@statrails.com --project=statrails-dev

gcloud compute ssh statrails-dev-1 --zone=us-central1-a --tunnel-through-iap \
  --account=aallen@statrails.com --project=statrails-dev
```

**Confirm that IAP SSH works (the second command gives you a shell) before removing the
old SSH rule.** If it fails, fix IAP first (the account needs the "IAP-secured Tunnel User"
role) and keep the old rule until it works. Only then:

```bash
gcloud compute firewall-rules delete default-allow-ssh \
  --account=aallen@statrails.com --project=statrails-dev
```

Check: `nc -vz -w 5 34.122.144.62 22` from your own machine times out, and the IAP command
still connects.

### 4. Install Caddy

On the VM:

```bash
sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy
sudo cp /opt/statrails/statrails/deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

### 5. Google OAuth client

In the Google Cloud console for `statrails-dev`:

1. **OAuth consent screen**: user type **External**, publishing status **Testing**, scopes
   `openid` and `email` only. Add each collaborator's Google account under **Test users**
   (limit 100). Only test users can sign in while the app is in testing.
2. **Credentials → Create OAuth client ID**: type **Web application**, authorized redirect URI
   `https://api.statrails.com/oauth/google/callback`.

Put the client ID and secret in `/etc/statrails/env` (mode 600, owned by root):

```
STATRAILS_AUTH=google
STATRAILS_PUBLIC_URL=https://api.statrails.com
GOOGLE_CLIENT_ID=...apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=...
STATRAILS_HOME=/opt/statrails/home
```

`STATRAILS_TOKEN` is not used in public mode (workers get per-user tokens), and
`STATRAILS_WS_TRACE` must not be set: the server refuses to start with it. Then install the
unit and start it:

```bash
sudo chmod 600 /etc/statrails/env && sudo chown root:root /etc/statrails/env
sudo cp /opt/statrails/statrails/deploy/statrails.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart statrails
journalctl -u statrails -n 20   # "StatRails server (public mode for https://api.statrails.com)"
```

Check from your own machine:

```bash
curl https://api.statrails.com/.well-known/oauth-protected-resource/mcp
# {"resource":"https://api.statrails.com/mcp","authorization_servers":["https://api.statrails.com"],...}
```

### 6. Unattended upgrades

```bash
sudo apt-get install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades
```

### 7. Nightly `accounts.db` backup

```bash
sudo apt-get install -y sqlite3
sudo cp /opt/statrails/statrails/deploy/statrails-backup.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now statrails-backup.timer
sudo systemctl start statrails-backup.service && ls -l /opt/statrails/backups   # -rw------- accounts-YYYYMMDD.db
```

Backups use SQLite's online `.backup`, are mode 600, and are kept 30 days.

### 8. Trial end date

The GCP free trial ends around **2027-01-22**. Before then, decide whether to upgrade the
billing account (the e2-micro is free-tier; the static IP and egress may not be).

## Running the server's admin commands

Run on the VM as the service user, with the same `STATRAILS_HOME`:

```bash
alias sradmin='sudo -u statrails env STATRAILS_HOME=/opt/statrails/home /opt/statrails/venv/bin/statrails admin'
sradmin invite alice@example.com            # also add her as a Google test user (step 5)
sradmin worker-token issue alice@example.com --label laptop   # printed once; send privately
sradmin list
sradmin worker-token list
sradmin worker-token revoke 1a2b3c4d        # id prefix from `worker-token list`
sradmin disable alice@example.com           # cuts sign-in, MCP tokens and workers
sudo systemctl stop statrails && sradmin purge alice@example.com && sudo systemctl start statrails
```

`purge` deletes the user's event-log lines and runs. It refuses to run while the server is
running. The account itself is kept; use `disable` to cut access.

## Updating the code

The repo is private, so code arrives as a git bundle (see the first-deployment script). After
updating, `sudo -u statrails /opt/statrails/venv/bin/pip install -e /opt/statrails/statrails`
(this pulls in `httpx`, a runtime dependency since public mode) and
`sudo systemctl restart statrails`.
