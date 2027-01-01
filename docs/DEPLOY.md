# Deployment & Operations Reference

> For day-to-day ops (restarting services, creating campaigns, etc.) see `docs/OPERATIONS.md`.
> This doc covers CI/CD, Docker environments, and server quirks relevant to development work.

---

## CI/CD — GitHub Actions

`reference/development-and-release.md` is authoritative for authorization,
promotion, versioning, release notes, evidence, and rollback. This section is
an operational inventory of implemented workflows:

| Workflow | Trigger | Target | Server |
|----------|---------|--------|--------|
| `deploy-dev.yml` | **Manual** (`gh workflow run deploy-dev.yml -f branch=X`) | `dev.pullallthethings.com` | `my-web-apps-dev` |
| `pull-request-validation.yml` | Pull request | Isolated GitHub runner/PostgreSQL | GitHub-hosted |
| `deploy-test.yml` | Approved push to **main** | `test.pullallthethings.com` | `my-web-apps-test` |
| `deploy-prod.yml` | Exact approved `prod-v*` attempt tag with enabled readiness and exact-SHA Test evidence | `pullallthethings.com` | `hetzner` |
| `publish-release.yml` | Successful production deployment | GitHub Release | GitHub-hosted |

- Each `development`, `test`, and `production` GitHub environment supplies its
  own `DEPLOY_HOST`, `DEPLOY_KNOWN_HOSTS`, and `DEPLOY_SSH_KEY` secrets plus a
  `DEPLOY_USER` variable. Keys are unique per environment and authorized only on
  the matching host. See `docs/DEPLOYMENT-CONTROLS.md` for the exact non-secret
  GitHub and SSH enforcement contract.
- Deployment resolves and checks out an exact commit and builds the image. Before
  the migration-running container can start, it creates and inspects an atomic
  environment-specific custom-format database backup plus rollback manifest.
  It then starts the image, verifies runtime version/environment/commit and
  database health, and verifies the Alembic head.
- Never create or recreate a production tag outside the Promotion to production
  gate. A successfully deployed or released tag is permanently immutable. A
  failed, unpublished attempt tag may be retired only by the separate manual,
  evidence-preserving process in `reference/development-and-release.md`.
- Deployment uses native OpenSSH with strict supplied known-host verification;
  it never accepts a newly scanned host key during a deployment. Bounded client
  keepalives detect a broken transport instead of leaving the workflow waiting
  indefinitely.
- The remote deployment program is the checked-in
  `deploy/patt-remote-deploy.sh` file. Workflows must not stream that program on
  SSH standard input: Docker Buildx can consume the remaining stream and allow
  the remote shell to reach end-of-file before later gates execute. Preparation
  and activation use separate SSH sessions. Preparation can build and create a
  verified backup but cannot start or migrate the application; it emits periodic
  non-secret backup progress and a `PATT_DEPLOYMENT_PREPARED` sentinel. A new
  session revalidates the sealed preparation record before activation. The
  runner allows at most 90 seconds for readiness, reports non-secret progress
  every 15 seconds, and requires `PATT_DEPLOYMENT_COMPLETE` after runtime
  identity, database health, migration head, and the atomic active-SHA marker
  are verified. Only after those gates, Development retains three and Test
  retains seven complete pre-deployment archive/manifest pairs. Retention
  fails closed on incomplete evidence; Production is never automatically
  pruned. Optional external-integration initialization is separately
  bounded and cannot block core web readiness.
- Production readiness is enabled after the reviewed #54/#55 foundation and
  readiness change. This setting is not promotion authority.
- Production preflight must still find a successful
  `Deploy to Test` run for the exact tag-target SHA. Containment in `main` is not
  sufficient evidence.

## Delivery authority

Branch, PR, test, and production flow is defined only in
`reference/work-management.md` and `reference/development-and-release.md`.
This runbook does not authorize merge, tags, deployment, environment changes,
or rollback.

Database backup, restore-rehearsal, and rollback decision boundaries are in
`docs/BACKUPS.md`. A failed verified-backup step blocks deployment before the
new container can run migrations. Live restore remains separately authorized
destructive work.

### Failed unpublished attempt tag

This is an exceptional release-control operation, not rollback. First preserve
the issue, exact annotated object, dereferenced commit, and failed run. Then use
the authenticated Windows GitHub CLI context for this read-only check:

```text
python3 scripts/validate_failed_tag_retirement.py \
  --gh-command gh.exe \
  --repository Shadowedvaca/PullAllTheThings-site \
  --tag prod-vX.Y.Z \
  --expected-tag-object EXACT_ANNOTATED_OBJECT_SHA \
  --expected-commit EXACT_DEREFERENCED_COMMIT_SHA \
  --failed-attempt EXACT_FAILED_RUN_ID:EXACT_FAILED_RUN_COMMIT_SHA
```

Repeat `--failed-attempt RUN_ID:COMMIT_SHA` for every Production push run ever
associated with a reused attempt tag. The validator rejects undeclared runs,
declared runs missing from GitHub history, commit mismatches, and any deploy job
that did not terminate unsuccessfully.

The check scans all Production runs for that tag and all Releases, rejects any
successful deploy completion, incomplete evidence, prior tag/commit mismatch,
or Release, and rechecks externally mutable state. It never changes GitHub.
Only Mike's explicit authority permits deletion of the exact validated ref.
Correction must then complete PR and exact-SHA Test promotion; recreation still
waits for a new Promotion to production approval and remains manual.

---

## Docker Environments

Three environments on **three separate servers**. Dev and test are shared CX23 nodes.

### Prod — `hetzner`

```
/opt/guild-portal/
├── docker-compose.guild.yml   ← prod-only compose (app-prod + db-prod)
├── .env.prod
└── ...
```

- `guild-portal-app-prod-1` / `guild-portal-db-prod-1` — host loopback port 8100
- Nginx proxies `pullallthethings.com` → 8100

```bash
ssh hetzner

# View prod logs
docker logs guild-portal-app-prod-1 -f

# Run a migration on prod (only with explicit permission)
docker exec guild-portal-app-prod-1 alembic upgrade head

# Access prod DB (only with explicit permission)
# The legacy Production volume currently contains patt_user / patt_db.
# Do not infer a non-empty volume's identity from POSTGRES_* container values.
docker exec guild-portal-db-prod-1 psql -U patt_user patt_db

# Restart prod app
docker compose -f /opt/guild-portal/docker-compose.guild.yml restart app-prod
```

### Dev — `my-web-apps-dev`

```
/opt/guild-portal/
├── docker-compose.dev.yml   ← single-env compose (app + db)
├── .env                     ← dev env vars; DB_PASSWORD must match db service
└── ...
```

- Service names: `app`, `db` — host loopback port 8100
- Nginx proxies `dev.pullallthethings.com` → 8100. See the upload ingress below.

```bash
ssh my-web-apps-dev

# View dev logs
docker compose -f /opt/guild-portal/docker-compose.dev.yml logs app -f

# Run a migration on dev
docker compose -f /opt/guild-portal/docker-compose.dev.yml exec app alembic upgrade head

# Access dev DB
docker compose -f /opt/guild-portal/docker-compose.dev.yml exec db psql -U guild_user guild_db

# Restart dev app
docker compose -f /opt/guild-portal/docker-compose.dev.yml restart app
```

### Test — `my-web-apps-test` (91.99.121.21)

Same layout as dev, using `docker-compose.test.yml` and `test.pullallthethings.com`.

```bash
ssh my-web-apps-test
docker compose -f /opt/guild-portal/docker-compose.test.yml logs app -f
```

---

## Forever upload ingress

The Windows Production target is
`https://uploads.pullallthethings.com/api/guild-sync/forever-upload`.
The historical route name remains in place for existing Forever installers and
also accepts the game-specific Retail public-note payload. Development and
Test use the same path on their own hostnames. The apps bind
to host loopback, and the databases stay on the Docker network.

For Development, use the
[Development vhost](../deploy/nginx/dev.pullallthethings.com.conf). Only the exact
HTTPS `POST /api/guild-sync/forever-upload` uses pairing and device credentials
in place of the shared site password. Nginx applies body, rate, and connection
limits and strips site auth and cookies from that request. The portal, other
API paths and static assets still require the existing site password. Test
continues to require its site password for uploads.

To activate an approved gateway change, back up the active Development vhost
outside the enabled configuration directory, preserve its other locations,
validate with `nginx -t`, then reload. Confirm an upload without a device key
gets the app's HTTP 401 and that portal requests still get the Nginx Basic
challenge. Restore the saved vhost and validate and reload it to roll back
the route exception.

For an approved Production rollout, use
[`deploy/nginx/uploads.pullallthethings.com.conf`](../deploy/nginx/uploads.pullallthethings.com.conf)
with the existing [Production portal vhost](../deploy/nginx/pullallthething.com.conf).
The upload vhost forwards only the exact POST path. The main vhost denies both
Forever upload prefixes. Follow the DNS and deployment owner approval process.
Provision the upload hostname's TLS certificate with the approved certificate
process before enabling its vhost. Validate the effective Nginx configuration
with `nginx -t` before reload. Ensure no older/default vhost forwards the
upload prefixes and test from outside on IPv4 and IPv6 where configured.
Do not publish the app or database port through the firewall.

After the hardened gateway is ready, set `FOREVER_UPLOAD_URL` in the approved
environment configuration to the exact HTTPS URL above. The app uses the
configured hostname and path to admit uploads. An empty value disables
pairing and uploads. Development and Test configure their own hostnames in
Compose.

For an approved Retail setup, provision a `guild_identity.guild_scopes` row
with a distinct `scope_key`, `game=retail`, `ruleset=live`, the confirmed guild
name and region, and its canonical home `realm_slug`. Leave the private notes
key unset for this paired import. The legacy Retail integration has its own
configuration. Verify receipt isolation with independently paired guilds.

Verify HTTPS, a 401 for the upload POST without a device credential, a 405 for
GET on the upload route, a denial on the main hostname, and external denial
of direct app and database connections. Verify request size and rate behavior
in an isolated gateway or approved non-production test. Smoke checks in
Production must avoid writing synthetic data to the guild.

For a quick rollback, disable the upload route at Nginx. The ordinary website
and local JSON exporter continue to function. Clear `FOREVER_UPLOAD_URL` in
the app configuration at the next authorized restart to disable both pairing
and upload admission. Preserve import receipts and revoke any affected keys
from the portal before re-enabling. A destructive schema rollback uses the
verified backup and owner authorization process.

## Known Deploy Quirks

### Chrome "GitHub 404" After Restart

If Chrome shows a GitHub Pages 404 immediately after a deployment:
- Chrome is serving a stale cached socket from when this repo used GitHub Pages
- **Fix:** `chrome://net-internals/#sockets` → **Flush socket pools** → reload
- Not a server problem — occasional, happens when deploys coincide with Chrome socket reuse

### CRITICAL: `/etc/hosts` Override on the Hetzner Prod Server

> **Full migration checklist: `docs/SERVER-IP-MIGRATION.md`**

The prod server has a mandatory `/etc/hosts` entry forcing the domain to its own IP:

```
5.78.114.224    pullallthethings.com www.pullallthethings.com
```

**Why:** After DNS migration from GitHub Pages, Google DNS served stale GitHub A records for 24+ hours.
Self-directed `curl` calls (health checks, smoke tests) hit GitHub 404s instead of the app.

**Why it's in two places:** `cloud-init` with `manage_etc_hosts: True` regenerates `/etc/hosts` from a
template on every boot. Entry lives in both `/etc/hosts` (active) and `/etc/cloud/templates/hosts.debian.tmpl` (survives reboots).

**If you change the server IP or migrate to a new server:** Update this entry before running any smoke tests.
See `docs/SERVER-IP-MIGRATION.md` for the full checklist.

---

## Local Development

```bash
# Create venv (first time)
python -m venv .venv

# Install dependencies
.venv/Scripts/pip install -r requirements.txt

# Run tests (unit only, no DB needed)
.venv/Scripts/pytest tests/unit/ -v

# Run dev server (requires .env with DATABASE_URL)
python scripts/run_dev.py
```

**Environment notes:**
- `JWT_SECRET_KEY` in `.env` must be 32+ bytes (PyJWT warns if shorter)
- DB-dependent tests require `TEST_DATABASE_URL` pointing to a running PostgreSQL instance
- Pure unit tests (smoke + pure function tests) pass without a live database
- `scheduler.py` contains emoji (🗑️) — always open with `encoding="utf-8"` in tests/scripts
