# Deployment


## 1. Purpose

This document explains how the web app runs on AWS. The goals are:

- a link anyone can open;
- HTTPS;
- a password;
- no secrets in the image or the repository;
- close to zero cost;
- no effect on other workloads in the same AWS account.

## 2. Target shape

```mermaid
flowchart LR
    U[User's browser] -->|HTTPS 443| C[Caddy<br/>TLS + password]
    subgraph EC2["EC2 instance (Docker Compose)"]
        C -->|app:8000| S[FastAPI + static page<br/>scout runner]
    end
    S -->|TLS| M[(MongoDB<br/>database: scout)]
    S -->|HTTPS| A[Adzuna API]
    S -->|HTTPS| O[OpenRouter]
```

| Part | Choice | Why |
|---|---|---|
| Compute | A new `t3.micro` instance, Ubuntu 24.04, of its own | A bad deploy cannot affect other apps |
| Region | `ap-south-1` (Mumbai) | Close to the users; one region is simpler to manage |
| Containers | Docker Compose with two services: `app` (Uvicorn serving FastAPI and the `web/` files) and `caddy` | One command to start, stop or update |
| HTTPS and password | Caddy, using a free `<ip>.sslip.io` name and `basic_auth` | Automatic certificates; the password check needs no app code |
| State | MongoDB Atlas, new database `scout`: checkpoints and the `runs` collection | Paused runs survive a restart; the instance itself keeps no data |
| Secrets | `.env` on the server only, permissions `600`, passed to the container at run time | Never in Git, never in the image |

## 3. AWS account and instance

The account is on AWS's **free plan**, which gives credits for 6 months instead of a fixed number of free hours.

| Item | Plan |
|---|---|
| Instance type | `t3.micro` (2 vCPU, 1 GB RAM) with a 1 GB swap file. Enough because MongoDB does not run on it. Use `t3.small` only if the console marks it free-plan eligible and credits allow. |
| Cost from credits | About US$11 a month: the instance about US$7.5, its public IPv4 address about US$3.6. |
| Check before launch | Billing console: credits left and expiry date. EC2 launch screen: "Free tier eligible" label on the type. |
| Teardown | When the app is no longer needed (§9). |

## 4. One-time setup

1. **Budget alarm first.** Billing → Budgets → a monthly cost budget of US$1 with an email alert. It covers the
   whole account.
2. **Key pair.** Create an SSH key pair for this instance only, and keep the private key outside the project folder.
3. **Security group** (new, for this app only).
   - Port 22 from your own IP only.
   - Ports 80 and 443 from anywhere.
   - Nothing else. Uvicorn's port 8000 is never opened to the internet.
4. **Instance.** Launch the type from §3 with a 20 GB gp3 disk.
5. **Elastic IP.** Allocate one and attach it to the instance. The app's address becomes `https://<ip-with-dashes>.sslip.io`.
6. **MongoDB Atlas**.
   - Create database `scout`.
   - Create user `scout_app` with only the `readWrite` role on `scout`.
   - Add the instance's Elastic IP to Atlas → Network Access (not `0.0.0.0/0`).
   - The connection string must use TLS (`mongodb+srv://`, or `tls=true`).
7. **Server packages.** Install Docker and the Compose plugin, add a 1 GB swap file, and turn on
   `unattended-upgrades`.
8. **Code.** Clone the repository, or copy a release archive while it is still private.
9. **Secrets.** Create `.env` from `.env.example` on the server and fill in the keys, `LLM_MODEL`,
   `FALLBACK_MODEL`, `MONGODB_URI` and `SITE_NAME`, then run `chmod 600 .env`.
10. **Password.** Run `docker run --rm caddy:2 caddy hash-password` and put the hash, not the password, in
   `BASIC_AUTH_HASH` inside single quotes. `compose.yaml` passes `SITE_NAME` and `BASIC_AUTH_HASH` to Caddy.

## 5. Files in the repository

| File | Content |
|---|---|
| `Dockerfile` | `python:3.12-slim`; dependencies installed with `uv` from the lock file; runs as a non-root user; starts `uvicorn --factory scout.server:make_app --host 0.0.0.0 --port 8000 --workers 1`. One worker, so the concurrent-run limit holds. |
| `.dockerignore` | Excludes `.env`, `.git`, `runs/`, tests and caches, so no secret or run data enters the image. |
| `compose.yaml` | `app` (env file `.env`, restart `unless-stopped`, port 8000 not published to the host) and `caddy` (ports 80 and 443, `Caddyfile`, volume for certificates). |
| `Caddyfile` | The site name, `basic_auth` with the hashed password, `reverse_proxy app:8000`. |

## 6. Deploy and update

```bash
git pull
docker compose up -d --build
docker compose ps                                 # both services "running"
curl -fsS https://<ip-with-dashes>.sslip.io/healthz -u user:password
docker compose logs -f app
```

**Smoke check after every deploy:**

1. Open the link and log in.
2. Run "Engineer, Texas" and answer the questions.
3. Confirm the brief appears and both downloads work.
4. Start another run and stop at the questions.
5. Run `docker compose restart app`, answer the questions, and confirm the run completes.

## 7. Security checklist

- [ ] `.env` is on the server only, mode `600`, and listed in `.gitignore` and `.dockerignore`.
- [ ] Port 8000 is not open in the security group; only Caddy is reachable.
- [ ] SSH is limited to one IP; password login for SSH is off (key only).
- [ ] The app password is long and random; only its hash is stored.
- [ ] The MongoDB user can read and write `scout` only, over TLS.
- [ ] The OpenRouter key has a credit limit.
- [ ] Logs do not contain keys: `docker compose logs app | grep -i "app_key\|sk-or\|mongodb"` returns nothing.

## 8. Cost

| Item | Expected cost |
|---|---|
| EC2 instance, disk, Elastic IP | About US$11 a month, paid from free-plan credits |
| MongoDB Atlas | US$0 on the free tier (a new database adds no cost) |
| Data transfer | US$0 at demo traffic |
| OpenRouter | About US$0.02 per run; capped by the key limit |
| Adzuna | US$0 (free key) |

## 9. Teardown

When the app is no longer needed:
1. Stop the containers.
2. Terminate the instance.
3. Release the Elastic IP.
4. Delete this app's security group and key pair.
5. Drop the `scout` database and the `scout_app` user.
6. Revoke the OpenRouter key and the app password.

Do not touch any other instance, security group or database. A stopped instance with an Elastic IP still costs
money, so release the IP even if you only stop the instance.
