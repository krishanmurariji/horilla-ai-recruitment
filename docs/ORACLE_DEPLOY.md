# Deploying to Oracle Cloud Always Free (replaces Render)

**Cost: $0 forever** if you stay inside Always Free: one Ampere A1 VM (up to 2 OCPU / 12 GB RAM in total), 200 GB block storage, 10 TB/month egress, plus a free DuckDNS domain and free Let's Encrypt HTTPS. Unlike Render's free tier there is no sleep/spin-down and no 90-day database expiry.

## 1. Create the VM
1. Sign up at cloud.oracle.com (card needed for verification only; choose **Always Free** resources and never click "Upgrade").
2. Compute -> Instances -> Create: image **Ubuntu 24.04** (aarch64), shape **VM.Standard.A1.Flex** with **2 OCPU / 12 GB** (the whole Always Free A1 allowance; don't go above it, see "Keeping it free"), boot volume 100 GB, upload your SSH public key.
3. If you get "Out of capacity", retry later or try another availability domain; it is a common Oracle issue.
4. Networking -> your VCN -> Security List -> add Ingress rules: TCP **80** and **443** from `0.0.0.0/0`.

## 2. Free domain
At duckdns.org create a subdomain (e.g. `arielhr`) and point it to the VM's public IP.

## 3. Bootstrap the VM
```bash
ssh ubuntu@<VM_PUBLIC_IP>
git clone https://github.com/krishanmurariji/horilla-ai-recruitment.git && cd ~/horilla-ai-recruitment
./scripts/oracle-bootstrap.sh      # installs Docker, opens 80/443 in iptables, adds swap
exit                                # log back in so the docker group applies
```

## 4. Configure and start
```bash
cd ~/horilla-ai-recruitment
cp .env.oracle.example .env.oracle && nano .env.oracle   # set domain + generate the 4 secrets
docker compose -f docker-compose.oracle.yml --env-file .env.oracle up -d --build
docker compose -f docker-compose.oracle.yml --env-file .env.oracle logs -f web
```
The first build on ARM takes ~10 minutes. The entrypoint runs `migrate` and `collectstatic` automatically. Open `https://<your-domain>/login/`.

## 5. Update later
```bash
git pull && docker compose -f docker-compose.oracle.yml --env-file .env.oracle up -d --build
```

## 6. Backups (do this, the VM is your only copy)
`scripts/oracle-backup.sh` writes a gzipped `pg_dump` to `backups/horilla_YYYYMMDD.sql.gz` and keeps only the newest one (`KEEP=3` in front of the command keeps three). It checks that the dump is complete before deleting the older one. Run it once by hand, then schedule it nightly. Run both from the folder you cloned into, because `$PWD` goes into the cron line:
```bash
./scripts/oracle-backup.sh && ls -lh backups/
(crontab -l 2>/dev/null; echo "30 20 * * * /bin/bash $PWD/scripts/oracle-backup.sh >> $PWD/backups/backup.log 2>&1") | crontab -
crontab -l
```
The VM clock is UTC: `30 20` is 02:00 IST. Results and errors go to `backups/backup.log`.

Copy the latest dump off the VM now and then. From your own PC:
```bash
scp ubuntu@<VM_PUBLIC_IP>:<repo folder>/backups/horilla_YYYYMMDD.sql.gz .
```

## Keeping it free
- Stay on Always Free shapes only (A1.Flex totalling <= 2 OCPU / 12 GB, or the AMD Micro). The old 4 OCPU / 24 GB allowance no longer applies to Always Free accounts, even if the Console banner on the Instances page still shows it.
- A new account starts with a 30-day trial that lets you create a bigger A1. When the trial ends, if your A1 instances total more than 2 OCPU / 12 GB, Oracle disables all of them and deletes them 30 days later unless you upgrade. The trial start date is under Billing & Cost Management -> Upgrade and Manage Payment. To shrink in time, go to Compute -> Instances -> your VM -> Edit -> shape: 2 OCPU / 12 GB. The VM reboots, and the containers come back on their own (`restart: unless-stopped`).
- Oracle can reclaim Always Free VMs that sit idle for 7 days (CPU, network and memory all under 20% at the 95th percentile). A real HR app with users won't trip it; on a quiet demo Oracle emails a warning first and then stops the VM, which you can start again. Converting the account to Pay-As-You-Go keeps Always Free resources free, but it needs a card and bills anything above the limits, and Oracle's docs don't say it removes the idle reclaim.
- Ollama is intentionally not in the stack. The A1 can run it, but leave it out unless you need the AI intake feature.

## 1 GB AMD Micro VM (VM.Standard.E2.1.Micro) instead of A1
Works, but it is slow and tight. Differences from the steps above:
- Bootstrap with more swap: `SWAP_GB=4 ./scripts/oracle-bootstrap.sh`
- Use the lean files: `docker compose -f docker-compose.oracle-micro.yml --env-file .env.oracle up -d --build` (single worker, no Redis/nginx; only `DOMAIN`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SECRET_KEY`, `POSTGRES_PASSWORD`, `DB_INIT_PASSWORD` are needed in `.env.oracle`).
- The first image build can take 20-40 minutes because of swap; later rebuilds are faster thanks to layer cache.
- Use `-f docker-compose.oracle-micro.yml` in `scripts/oracle-backup.sh` too (edit the filename).
- Better: retry creating an **A1.Flex** instance in Mumbai every so often (capacity frees up); it has 12x the RAM and is still free.
