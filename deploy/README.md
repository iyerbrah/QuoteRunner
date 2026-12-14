# Deploying QuoteRunner

The app runs as a systemd service on `127.0.0.1:8000`. The nginx that already
runs on the VPS proxies `quoterunner.ramiyer.tech` to it, and certbot adds
HTTPS. No Docker.

```
browser ──HTTPS──> Cloudflare ──> nginx (:443) ──HTTP──> uvicorn (127.0.0.1:8000, 2 workers) ──> Postgres (127.0.0.1:5432)
                                                                          ├──> OpenAI API
                                                                          └──> headless Chromium ──> the carrier portals (same app)
```

## First deploy (run these yourself on the VPS)

**1. DNS.** Add an A record `quoterunner` → the VPS's IP at your DNS provider, then check:

```bash
dig +short quoterunner.ramiyer.tech      # should print the VPS IP
```

**2. Check what's installed.**

```bash
python3 --version        # needs 3.12 (Ubuntu 24.04 has it)
nginx -v
certbot --version        # if missing: sudo apt install certbot python3-certbot-nginx
ss -ltnp | grep ':8000'  # should print nothing; if another app uses 8000, pick another
                         # port and change it in quoterunner.service AND nginx-quoterunner.conf
```

**3. Get the code.**

```bash
sudo mkdir -p /opt/quoterunner && sudo chown ram:ram /opt/quoterunner
git clone https://github.com/iyerbrah/QuoteRunner.git /opt/quoterunner
cd /opt/quoterunner
```

**4. Install.** (If `venv` fails, `sudo apt install python3.12-venv` first.)

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
sudo venv/bin/python -m playwright install-deps chromium   # Chromium's system libraries, once
venv/bin/python -m playwright install chromium             # the browser itself, as ram
```

Check that the browser starts (prints `ok`):

```bash
venv/bin/python -c "from playwright.sync_api import sync_playwright as p; b = p().start().chromium.launch(); print('ok')"
```

**4b. Postgres.** Skip the first line if `systemctl is-active postgresql` already says `active`.
Pick a long random password and keep it only in `.env`.

```bash
sudo apt install postgresql
sudo -u postgres psql -c "CREATE ROLE quoterunner LOGIN PASSWORD 'CHANGE-ME';"
sudo -u postgres psql -c "CREATE DATABASE quoterunner OWNER quoterunner;"
```

The app creates its tables on start. Postgres listens on 127.0.0.1 only by default; keep it that way.

**5. Secrets.** Copy the template, fill in the key, lock it down. Never commit it.
On a server that already has a `.env` (the live one does, with a working
`OPENAI_API_KEY`), keep it: `cp -n` won't overwrite it, and you only add
`DATABASE_URL`.

```bash
cp -n .env.example .env  # -n: never overwrite an existing .env
nano .env                # OPENAI_API_KEY=..., DATABASE_URL=postgresql+psycopg://quoterunner:PASSWORD@127.0.0.1:5432/quoterunner,
                         # and a lower DAILY_COST_CAP_USD (e.g. 0.50) for the public site
chmod 600 .env
```

Also set a monthly spend limit on the OpenAI dashboard.

**6. Start the app.**

```bash
sudo cp deploy/quoterunner.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now quoterunner
curl http://127.0.0.1:8000/healthz       # {"status":"ok"}
```

**7. Add the nginx site.** Always run `nginx -t` before a reload, so a typo can't
take down the other sites on this server. The first file makes nginx take each visitor's
IP from Cloudflare's `CF-Connecting-IP` header, trusted only from Cloudflare's addresses; it
applies to every site on the server, which is right when Cloudflare is in front of all of them.

```bash
sudo cp deploy/nginx-cloudflare-realip.conf /etc/nginx/conf.d/cloudflare-realip.conf   # already there on the current VPS
sudo cp deploy/nginx-quoterunner.conf /etc/nginx/sites-available/quoterunner
sudo ln -s /etc/nginx/sites-available/quoterunner /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
```

(If your nginx uses `/etc/nginx/conf.d/` instead, copy the file there as `quoterunner.conf`.)

**8. HTTPS.**

```bash
sudo certbot --nginx -d quoterunner.ramiyer.tech
```

Then open https://quoterunner.ramiyer.tech.

## Every redeploy

Merging to `main` deploys by itself (below). By hand, on the server:

```bash
cd /opt/quoterunner && ./deploy/deploy.sh
```

It pulls, installs requirements and the matching Chromium, restarts the service and checks
`/healthz`, stopping at the first failure. `/healthz` returns the model and the commit, so you
can see which code is live.

## Deploys from GitHub

After CI passes on a push to `main`, [.github/workflows/deploy.yml](../.github/workflows/deploy.yml)
SSHes to the server as `qrdeploy` and passes the commit. That user's key can run one thing:
`/usr/local/sbin/quoterunner-deploy <commit>` (root-owned, from
[server/quoterunner-deploy](server/quoterunner-deploy)). It fetches the commit, refuses it unless
it's on `main`, moves `/opt/quoterunner`'s `main` to it, installs requirements and Chromium as
`ram`, restarts, and waits for `/healthz` to report that commit. If it doesn't within 60 s, it
goes back to the commit before and the deploy fails. It also refuses to run if someone edited
tracked files on the server. `deploy.sh` keeps working by hand.

- **Roll back:** Actions → Deploy → Run workflow with an older SHA from `main`, or on the server
  `sudo /usr/local/sbin/quoterunner-deploy rollback`.
- **History:** `/var/lib/quoterunner-deploy/history`.
- **GitHub settings:** the `DEPLOY_SSH_KEY` secret (private key), the `DEPLOY_HOST` variable
  (the server's IP: the hostname goes through Cloudflare, which doesn't pass SSH) and
  `DEPLOY_KNOWN_HOSTS` (the server's pinned host key; the runner uses `StrictHostKeyChecking=yes`).

One-time setup on the server, with the public half of the key:

```bash
cd /opt/quoterunner && git pull --ff-only
sudo bash deploy/server/setup-github-deploy.sh /path/to/quoterunner_deploy.pub
```

It installs the script, creates `qrdeploy` (no password, no shell access: its key runs only the
deploy script) and one sudoers line for exactly that script. It's a separate user from Jhola's
`deploy`, whose setup rewrites that user's key file. Re-run it after changing
`deploy/server/quoterunner-deploy`, since the installed copy doesn't update itself.

## Day to day

| What | Command |
|---|---|
| Live logs | `journalctl -u quoterunner -f` |
| Status | `systemctl status quoterunner` |
| Restart | `sudo systemctl restart quoterunner` |
| Back up the data | `pg_dump -h 127.0.0.1 -U quoterunner quoterunner \| gzip > ~/quoterunner-$(date +%F).sql.gz` |
| Requests, LLM cost, errors | https://quoterunner.ramiyer.tech/ops (metadata only, no field values) |

## Before you share the link

- [ ] On your phone: open a sample packet, approve it, submit to the carriers, open the comparison.
- [ ] Spend caps work: set `DAILY_COST_CAP_USD=0` in `.env`, `sudo systemctl restart quoterunner`,
      start a sample packet, and see that it's refused with the spending-limit message. (The check blocks once
      today's spend is at or above the cap, so 0 blocks the first message.) Then set it back.
- [ ] `.env` is not in git: `git log --all -- .env` prints nothing.
- [ ] Add a free uptime monitor (e.g. UptimeRobot) on https://quoterunner.ramiyer.tech/healthz.

## Notes

- **Rate limit and real IPs.** nginx takes the visitor's IP from Cloudflare (step 7) and passes
  it on in `X-Forwarded-For`; uvicorn runs with `--proxy-headers --forwarded-allow-ips 127.0.0.1`,
  so it trusts that header only from nginx on this machine. The limit is counted in Postgres per
  IP and per workspace cookie, so both workers share it and a restart doesn't reset it.
- **The /evals page** reads the committed `evals/reports/*.json`, so it shows the same runs as
  GitHub after each `git pull`. No need to run evals on the server.
- **Carrier portals.** The five fictional carrier portals live in this same app (`/portals/...`),
  and the submission agent drives them in headless Chromium at `PORTAL_BASE_URL`, which defaults to
  `http://127.0.0.1:8000`, the app's own address behind nginx. If you change the port in
  `quoterunner.service`, set `PORTAL_BASE_URL` in `.env` to match. The first submission after a
  deploy learns each portal page's field mapping (a few LLM calls); it's cached in Postgres
  after that. At most `PORTAL_PARALLEL` (2) browser pages run at once (the VPS has 1 vCPU).
