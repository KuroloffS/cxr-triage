# Deploying

There are two ways to put this online:

| | What visitors get | Cost and effort |
|---|---|---|
| **Static demo on GitHub Pages** (the live demo) | A real run, frozen: the worklist, each study's heat map, scores and audit trail, and the audit log as JSON. Nothing runs behind it, so there is no DICOM viewer or API | Free, no server. Export again whenever you want new results |
| **Full stack on a server** | Everything, live: DICOM in, the model, the DICOM viewer and the API | A VM with Docker and a domain name |

## Static demo on GitHub Pages

1. Run the stack locally and send it some studies (see the README):

   ```powershell
   docker compose up -d --build --wait
   .venv\Scripts\python scripts\send_studies.py -n 25 --negative-controls
   ```

2. Export the pages:

   ```powershell
   .venv\Scripts\python scripts\export_static.py
   ```

   This writes `site/`: the worklist as `index.html`, one page per study, the images as JPEG, and the results and audit records as JSON. The images are read through the API, so each study's audit trail shows the export as `VIEWED` by `static-export`. To check it locally, run `python -m http.server -d site 8090` and open http://localhost:8090.

3. Commit `site/` and push. The **Pages** workflow (`.github/workflows/pages.yml`) renders the pages again from `site/json/snapshot.json`, adds the link to the repository, and publishes them.
4. Once per repository, go to **Settings → Pages → Build and deployment** and set **Source** to **GitHub Actions**. The demo is then at `https://OWNER.github.io/REPO/`.

A change to the look of the pages (`triage/web.py`) needs no new export: the workflow renders them again on push. To do the same locally, run `python scripts/export_static.py --render-only`.

---

## Full stack on a server

The production stack (`deploy/compose.yml`) runs on one Linux server with Docker, on x86 or ARM:

```
internet ──443──► Caddy (HTTPS) ──► API: worklist, study pages, audit
                               └──► /pacs/: Orthanc study browser + Stone DICOM viewer
modality ──4242 (server localhost only; reach it over SSH)──► Orthanc ──► worker
```

There are two access modes, picked when you run `deploy/setup.sh`:

| Mode | Who can see it | What visitors can do |
|---|---|---|
| `--public` (portfolio) | anyone with the link, no login | Browse everything: worklist, heat maps, scores, audit trail, DICOM viewer. Nothing can be changed. Caddy forwards only read requests to Orthanc, plus its search query. Uploads, edits, deletes, scripts and jobs get `403` |
| default (private) | one login (Caddy basic auth) | Browse; the audit log records the logged-in user |

In both modes the API, Orthanc's REST port and the worker are never published, and DICOM listens on the server's localhost only.

> Demo software for public NIH data. Do not send real patient data to it. It has
> no clinical validation, no regulatory clearance, and no PHI controls beyond what is described here.

---

## Full stack for free: Oracle Cloud ARM VM + DuckDNS

Oracle's Always Free tier includes Ampere ARM capacity, which is plenty for this stack. It uses about 1 GB of RAM in total and fits in 2 CPUs / 12 GB. CI publishes the image for both `amd64` and `arm64`.

### 1. Oracle account and VM

1. Sign up at https://cloud.oracle.com/free. A card is needed for identity verification. **Pick your home region carefully**: it can't be changed, and ARM capacity runs out in some regions.
2. Optional, but it avoids surprises: Oracle may reclaim *idle* Always Free VMs on free-trial accounts. Upgrading the account to **Pay As You Go** keeps Always Free resources free and stops reclamation. Set a budget alert of $1 under **Billing → Budgets**, so anything billable is caught at once.
3. Go to **Compute → Instances → Create instance**, then set:
   * **Image:** Canonical Ubuntu 24.04.
   * **Shape:** Ampere `VM.Standard.A1.Flex` with **2 OCPU / 12 GB**, which is within the free allowance.
   * **Networking:** keep "Assign a public IPv4 address".
   * **SSH keys:** upload your public key (`~/.ssh/id_ed25519.pub`).
   * **Boot volume:** 50 GB.

   If you get "Out of capacity", try another availability domain or try again later. Free ARM capacity can stay sold out for days. In that case let `deploy/oci_launch_retry.py` retry for you. It needs an API key in `~/.oci/config` (**My profile → Tokens and keys → Add API key**) and `pip install oci`:

   ```bash
   python deploy/oci_launch_retry.py --subnet-name "<your public subnet>" \
       --ssh-key ~/.ssh/id_ed25519.pub --check   # resolves everything, launches nothing
   python deploy/oci_launch_retry.py --subnet-name "<your public subnet>" \
       --ssh-key ~/.ssh/id_ed25519.pub           # alternates 2:12 and 1:6, one try every ~2 min
   ```

   It stops at the first VM it gets (or if one with the same name already exists) and prints `PUBLIC_IP=...`. The stack needs about 1 GB, so the 1 OCPU / 6 GB fallback is enough for a demo.
4. Open ports 80 and 443 in the cloud firewall. Go to **Networking → Virtual cloud networks → (your VCN) → Subnets → (subnet) → Security list → Add ingress rules**. Add two rules with source `0.0.0.0/0`, protocol TCP, and destination ports `80` and `443`.

### 2. Free domain name (DuckDNS)

HTTPS needs a hostname. Sign in at https://www.duckdns.org, add a subdomain such as `cxr-triage`, and set its IP to the VM's public IP. Your demo's address is then `https://cxr-triage.duckdns.org`.

### 3. Prepare the VM

SSH in as `ubuntu@<public-ip>`, then:

```sh
# Oracle's Ubuntu images reject everything except SSH in iptables: allow web traffic.
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
sudo netfilter-persistent save          # (do not enable ufw on Oracle images)

# Docker Engine + compose plugin: https://docs.docker.com/engine/install/ubuntu/
# then let the ubuntu user run docker:
sudo usermod -aG docker ubuntu && exit  # log in again for the group to apply

sudo mkdir -p /opt/cxr-triage && sudo chown ubuntu: /opt/cxr-triage
git clone https://github.com/OWNER/REPO.git /tmp/cxr
cp -r /tmp/cxr/deploy /tmp/cxr/orthanc /opt/cxr-triage/
REPO_URL=https://github.com/OWNER/REPO \
  sh /opt/cxr-triage/deploy/setup.sh --public cxr-triage.duckdns.org ghcr.io/OWNER/REPO:latest
```

`setup.sh --public` writes `deploy/.env` with mode 600. It holds random passwords for the pipeline's Orthanc account and for the viewer account that only Caddy uses.

### 4. Let GitHub deploy it

1. Push the repo to GitHub. The **CI** workflow tests the code, runs the whole stack with a DICOM smoke test, then publishes `ghcr.io/OWNER/REPO` for amd64 and arm64.
2. Make the image public. On GitHub, go to **your profile → Packages → REPO → Package settings → Change visibility → Public**. The server can then pull it without credentials. The deploy job logs in anyway, so this step is optional.
3. Create a deploy key on **your own machine**, and allow it on the VM:

   ```sh
   ssh-keygen -t ed25519 -N "" -C github-deploy -f cxr-deploy-key
   ssh-copy-id -i cxr-deploy-key.pub ubuntu@cxr-triage.duckdns.org
   ssh-keyscan cxr-triage.duckdns.org > cxr-known-hosts
   ```

4. In the repository, open **Settings → Environments → New environment** and name it `production`. Then add the following. Put the variables at repository level (**Settings → Secrets and variables → Actions**), so that CI can see `DEPLOY_HOST`.

| Kind | Name | Value |
|---|---|---|
| Variable | `DEPLOY_HOST` | `cxr-triage.duckdns.org` |
| Variable | `DEPLOY_DOMAIN` | `cxr-triage.duckdns.org` |
| Variable | `DEPLOY_USER` | `ubuntu` |
| Secret | `DEPLOY_SSH_KEY` | contents of `cxr-deploy-key`, the private key |
| Secret | `DEPLOY_KNOWN_HOSTS` | contents of `cxr-known-hosts` |

5. Push to `main`, or go to **Actions → CI → Run workflow**. The deploy job ships the compose files, pulls `ghcr.io/OWNER/REPO:sha-<commit>`, restarts the stack and prints `/health`.

To start it by hand instead:

```sh
cd /opt/cxr-triage && docker compose -f deploy/compose.yml --env-file deploy/.env up -d
```

### 5. Load the demo studies

DICOM only listens on the VM's localhost, so send through an SSH tunnel from your PC, where the NIH images are:

```sh
ssh -N -L 4242:localhost:4242 ubuntu@cxr-triage.duckdns.org      # leave this running
python scripts/send_studies.py -n 50 --negative-controls          # in another terminal
python scripts/smoke_test.py --api https://cxr-triage.duckdns.org
```

Open `https://cxr-triage.duckdns.org`. The worklist fills within a minute, and each study links to its heat map, scores, audit trail and the DICOM viewer.

---

## Private mode (one login)

Run `setup.sh` without `--public`:

```sh
sh deploy/setup.sh triage.example.org ghcr.io/OWNER/REPO:latest radiologist
```

It prints a random password once. Caddy asks for it on every page. The same account is registered in Orthanc, so the browser's login also opens the viewer. The audit log records that user as the actor; a client can't spoof it, because the `X-User` header it sends is overwritten.

## Operations

| Task | How (on the server, in `/opt/cxr-triage`) |
|---|---|
| Status / logs | `docker compose -f deploy/compose.yml --env-file deploy/.env ps` / `… logs -f worker` |
| Health | `https://DOMAIN/health` reports Orthanc, the worker heartbeat and the audit count |
| Audit integrity | `https://DOMAIN/audit/verify` |
| Roll back | **Actions → Deploy → Run workflow**, then enter an earlier `sha-…` tag |
| Backup | `sh deploy/backup.sh /var/backups/cxr-triage` takes an online SQLite backup plus an Orthanc tarball. Run it from cron and copy the result off the VM |
| New credentials | delete `deploy/.env`, run `setup.sh` again, then `up -d` |
| New thresholds | run `scripts/evaluate.py`, commit `triage/thresholds.json`, push |
