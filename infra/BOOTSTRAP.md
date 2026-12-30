# Bootstrap — one-time manual setup

Everything else is Terraform applied by CI. This file records the steps that can't be, so the
setup is reproducible and auditable. Check items off as they're done and add the date. This repo
is public: real account and project IDs go in your gitignored `.env`, never in this file.

## Why this exists

Terraform needs somewhere to keep state and a way for CI to authenticate before it can manage
anything. That chicken-and-egg step runs **locally**, once per cloud. After it, CI authenticates
with short-lived OIDC tokens — no long-lived cloud keys in GitHub.

## When each section runs

Infrastructure is added only when the next slice needs it (see [docs/roadmap.md](../docs/roadmap.md)).

| Milestone | Sections |
| --- | --- |
| M0 | 1 (tooling), 2 (accounts and safety rails), 3 (GCP + GitHub auth only) — enough for the local bot and CI |
| M1 | 3 (rest of GCP), 4 (Neon, Cloudflare), 5 (GCP bootstrap), 6 (`shared` + `gcp` stacks) |
| M7 | 3 (Azure), 5 (add Azure to bootstrap), 6 (`azure` stack) |
| M8 | 3 (AWS), 5 (add AWS to bootstrap), 6 (`aws` stack) |

Budget alerts on GCP happen on M0 day 1. MFA on GitHub, Google, Neon and Cloudflare is scheduled
for the start of M2 (#36), and Azure and AWS get MFA and budget alerts at the start of M7 and M8.
Until then, those accounts rely on strong, unique passwords.

## 1. Local tooling

The bootstrap runs from Windows or macOS. Commands are identical in both unless a block is
labeled per shell.

| Tool | Required | Purpose | Windows (winget) | macOS (Homebrew) |
| --- | --- | --- | --- | --- |
| git | Yes | Source control | `winget install Git.Git` | `brew install git` |
| terraform | Yes | Bootstrap apply; local `plan` / `fmt` / `validate` | `winget install Hashicorp.Terraform --version <pin>` | `brew install hashicorp/tap/terraform` |
| gcloud | Yes | Bootstrap: GCS state bucket, Workload Identity Federation | `winget install Google.CloudSDK` | `brew install --cask gcloud-cli` |
| az | Yes | Bootstrap: Entra app + federated credentials | `winget install Microsoft.AzureCLI` | `brew install azure-cli`, or `uv tool install azure-cli --python 3.12` |
| aws | Yes | Bootstrap: IAM OIDC provider + deploy role | `winget install Amazon.AWSCLI` | Official installer (below) |
| gh | Yes | Repo settings, branch protection, Actions secrets, milestones | `winget install GitHub.cli` | `brew install gh` |
| docker | Yes | Local `docker-compose` dev, image builds | `winget install Docker.DockerDesktop` (WSL2 backend) | `brew install --cask docker` |
| python + uv | Yes | App, tests, tooling | `winget install Python.Python.3.12` + `winget install astral-sh.uv` | `brew install python@3.12 uv` |
| node | Optional | Needed only for the npm tools below | `winget install OpenJS.NodeJS.LTS` | `brew install node` |
| neonctl | Optional | Branches and connection strings while debugging (the bootstrap script uses the API directly) | `npm i -g neonctl` | `npm i -g neonctl` |
| wrangler | Optional | Local Pages testing (Terraform uses the API token) | `npm i -g wrangler` | `npm i -g wrangler` |

**macOS: AWS CLI.** Use AWS's signed installer instead of the Homebrew formula, which compiles
cmake, OpenSSL and Python wherever Homebrew has no prebuilt bottles:

```bash
curl -o AWSCLIV2.pkg "https://awscli.amazonaws.com/AWSCLIV2.pkg"
sudo installer -pkg AWSCLIV2.pkg -target /
rm AWSCLIV2.pkg
```

**Older macOS (Homebrew Tier 3).** Homebrew builds every formula from source
there, which can take an hour or fail. Prefer vendor installers, casks and `uv tool install`.
Verified on a Tier 3 macOS: terraform from `hashicorp/tap`, the AWS `.pkg` and az via `uv tool install`
all install in seconds. If you use the python.org Python, run
`"/Applications/Python 3.12/Install Certificates.command"` once, or anything that downloads over
HTTPS with that Python (pip, installer scripts) fails with `CERTIFICATE_VERIFY_FAILED`.

**Terraform version.** [`.terraform-version`](../.terraform-version) is the single pin; the bootstrap
stack's `required_version` and the CI `setup-terraform` step must use the same value. Install exactly that version on every machine.
Don't use `brew install terraform`: Homebrew core froze at 1.5.7 after the license change, so it
silently drifts from CI. Use the `hashicorp/tap` formula above.

**Windows path length.** Terraform's provider cache nests deeply and can exceed the 260-character
path limit. Clone to a short path (e.g., `C:\src\spanish-support-chatbot`) and enable long paths:

```powershell
git config --global core.longpaths true
```

**Line endings.** [`.gitattributes`](../.gitattributes) forces LF, so leave `core.autocrlf` unset
(or `input`). If a Windows checkout predates `.gitattributes`, run `git add --renormalize .` once.

- [x] Terraform installed at the version in `.terraform-version` (`terraform version` matches)
- [ ] AWS CLI upgraded to current v2 (`winget upgrade Amazon.AWSCLI` / rerun the `.pkg` on macOS)
- [ ] Azure CLI upgraded (`az upgrade`; `uv tool upgrade azure-cli` if installed with uv)

## 2. Accounts and safety rails

GCP project IDs are globally unique, so GCP usually appends a numeric suffix to the name. Use the
IDs, not the display names, in commands and Terraform. This repo is public: record the real IDs in
your gitignored `.env` (and later as GitHub Actions secrets), never in committed files.

| Display name | Project ID | Billing |
| --- | --- | --- |
| `chatbot-demo` | `<demo-project-id>` | Linked (Cloud Run and friends) |
| `chatbot-gemini` | `<gemini-project-id>` | **Not linked**: keeps the Gemini key on the free tier |

- [x] GCP project `chatbot-demo` created; ID saved as `GCP_PROJECT_ID` in `.env`
- [x] GCP project `chatbot-gemini` created; ID saved as `GCP_GEMINI_PROJECT_ID` in `.env`
- [x] Billing linked to `chatbot-demo` only (Billing → Account management → linked projects)
- [x] Gemini API key created in AI Studio under `chatbot-gemini`; stored in `.env` only
- [ ] $1 budget alerts on GCP, Azure and AWS. On GCP, one alert for the whole billing account
      (it may also pay for other projects) plus one scoped to `chatbot-demo`. GCP done, with
      $1/month spend caps on Cloud Run and the Gemini API in `chatbot-demo`; Azure and AWS pending
- [ ] MFA on every account (GCP, Azure, AWS, GitHub, Neon, Cloudflare)
- [x] Tag/label convention `project=showcase` documented and applied
- [ ] AWS: IAM user for daily work with MFA, used through the `showcase` CLI profile; root used only for account-level tasks
- [ ] AWS: $100 credit activities completed; any EC2 instance or database created for them deleted immediately

## 3. Authenticate the CLIs

Use the least privilege that still lets the bootstrap stack run. The cloud CLIs store their own
credentials (gcloud ADC, AWS profiles, `az login`, `gh auth`), so none of them go in `.env`,
`.tfvars` or any committed file.

**GCP: use a dedicated gcloud configuration.** If you have other GCP projects, your default
configuration and ADC quota project probably point at one of them, so commands and Terraform runs
for this repo would silently hit the wrong project. A named configuration keeps them apart:

```bash
gcloud config configurations create ssc
gcloud config set account <your-google-account>
gcloud config set project <demo-project-id>
gcloud auth login
gcloud auth application-default login   # gives Terraform Application Default Credentials
gcloud auth application-default set-quota-project <demo-project-id>
```

Switch with `gcloud config configurations activate ssc` (or `default` for other work). ADC is
shared across configurations, so rerun the `set-quota-project` line after working on another
project.

```bash
# AWS: named profile for the daily IAM user (see section 2). Not needed until M8.
aws configure --profile showcase

# Azure
az login
az account set --subscription <subscription-id>

# GitHub: Terraform's GitHub provider reuses the gh token
gh auth login
```

Then point the tools at the profile and token for the current shell:

```powershell
# Windows (PowerShell)
$env:AWS_PROFILE  = "showcase"
$env:GITHUB_TOKEN = (gh auth token)
```

```bash
# macOS (zsh/bash)
export AWS_PROFILE=showcase
export GITHUB_TOKEN="$(gh auth token)"
```

- [x] gcloud user + ADC logged in
- [ ] AWS profile configured
- [ ] Azure subscription selected
- [x] gh logged in with access to `ramirez-ai-labs`

## 4. Provider API tokens (Neon, Cloudflare)

These providers don't support OIDC, so they're the only long-lived credentials. Scope them tightly
and keep them out of anything a PR can reach.

| Value | Where to create | Scope | Lives in |
| --- | --- | --- | --- |
| `NEON_API_KEY` | A Neon **organization of its own** for this project → Settings → API keys (organization key) | Can't reach other projects' databases | `.env` only. **Never in CI** (ADR 0006) |
| `CLOUDFLARE_API_TOKEN` | Cloudflare → Manage Account → **Account API Tokens** → custom token | Cloudflare Pages: Edit, Turnstile: Edit. Never the global API key | `.env`, and the `prod` **environment** secret |
| `CLOUDFLARE_ACCOUNT_ID` | `npx wrangler whoami`, or the dashboard | Not secret, but kept out of public logs | `.env`, and the `prod` **environment** secret |

The Cloudflare values are **environment** secrets of `prod`, not repository secrets, so only jobs you
approve can read them and no PR job ever sees them. A Cloudflare token can't be limited to one Pages
project, so it reaches every Pages site in the account.

For local runs, copy [`.env.example`](../.env.example) to `.env` (gitignored), fill it in, and load
it into the current shell:

```powershell
# Windows (PowerShell)
Get-Content .env | Where-Object { $_ -match '^\s*([^#][^=]*)=(.*)$' } |
  ForEach-Object { Set-Item "env:$($Matches[1].Trim())" $Matches[2] }
```

```bash
# macOS (zsh/bash)
set -a; source .env; set +a
```

Store the Cloudflare values for CI as `prod` environment secrets (each prompts for its value, so it
never lands in shell history):

```bash
gh secret set CLOUDFLARE_API_TOKEN --env prod
gh secret set CLOUDFLARE_ACCOUNT_ID --env prod
```

- [x] Neon: an organization of its own, its organization API key in `.env` (2026-11-01)
- [x] Cloudflare: account API token (Pages and Turnstile only) and account ID in `.env` (2026-11-01)
- [x] Cloudflare values stored as `prod` environment secrets (2026-11-01)

### Turnstile secret (M1, once, and to rotate)

The chat widget's server-side secret is stored by Cloudflare's provider in the `shared` state, which
only `tf-apply` can read. The API reads its own copy from Secret Manager. To create or rotate that
copy, after the apply that creates the `turnstile-secret` container:

```bash
bash infra/scripts/turnstile-secret.sh
```

It rotates the secret through Cloudflare's API, so the old one stops working at once. It then stores
the new one without printing it, and destroys older versions. Redeploy afterwards, because instances
read the secret when they start.

- [x] M1: Turnstile secret rotated and stored, 2026-11-01 (this also retires the copy PR jobs could read before
  the state bucket's policy was made authoritative)

### Session HMAC key (M3, once, and to rotate)

The master key for the sessions' placeholder HMACs (ADR 0008). After the apply that creates the
`session-hmac-key` container, and before the deploy that reads it:

```bash
bash infra/scripts/session-hmac-key.sh            # first time; refuses if a value exists
bash infra/scripts/session-hmac-key.sh --rotate   # replaces it, and destroys older versions
```

It generates the value and stores it without printing it. Redeploy after rotating, because instances
read the secret when they start. Rotating loses nothing that matters: values seen before get new
placeholder numbers in sessions already open.

- [ ] M3: session HMAC key stored

### Create the Neon project (M1, once)

Neon isn't in Terraform ([ADR 0006](../docs/adr/0006-neon-outside-terraform.md)): its provider saves
live passwords in state on every refresh, and roles it creates get `neon_superuser`. Instead, after
the apply that creates the empty `neon-owner-urls` secret, run the checked-in script from the repo
root:

```bash
bash infra/scripts/neon-bootstrap.sh
```

It creates the `spanish-support-chatbot` project in AWS us-east-1 (Postgres 17, compute fixed at
0.25 CU, so the free 100 CU-hours a month last 400 hours) with the `main` branch, the `chatbot`
database and the `chatbot_owner` role. It stores the owner's connection string in
`neon-owner-urls` without printing it. It's safe to rerun: an existing project is kept, and a stored
connection string isn't replaced.

App roles are created by SQL migrations, each with only its own grants. Their connection strings
go straight into the secret their reader already has.

To rotate the owner password, for example after it was exposed, run
`bash infra/scripts/neon-bootstrap.sh --rotate-owner`. It resets the password through Neon's API,
stores the new connection string, and destroys the older versions.

- [x] Neon project created and the owner connection string stored (2026-11-01)

### Run migrations and set role passwords (as they're added)

Migrations in [`migrations/`](../migrations/) are plain SQL, applied in order and recorded in
`schema_migrations`. An edited migration stops the run, so you fix forward with a new file. They run
as the Neon owner, read from Secret Manager straight into the command's environment:

```bash
export MIGRATIONS_DATABASE_URL="$(gcloud secrets versions access latest \
  --secret neon-owner-urls --project "$GCP_PROJECT_ID" |
  python3 infra/scripts/neon_secret_json.py get main)"
uv run python migrations/migrate.py --status   # read-only: what's applied and pending
uv run python migrations/migrate.py            # apply what's pending
uv run python migrations/grants.py             # read-only: each app role's privileges
unset MIGRATIONS_DATABASE_URL
```

Once the `dev` branch exists (below), apply every migration there too: run the same commands with
`get dev`. The indexing workflow checks `dev` before `main`, so both need the
same schema.

**Apply a migration before deploying code that uses it.** Migrations get their own PR. Merge it, run
`migrate.py`, and only then merge and deploy the code that reads or writes the new schema. Deploying
first means the app writes a column that doesn't exist yet: the write fails, and the row is lost.
(This happened once with `0003`: one usage row was lost, and the chat itself was unaffected.)

When a migration adds an app role, give it a password. The script generates one, sets it over the
owner's TLS connection (Neon accepts only plain passwords, not SCRAM hashes), and stores the role's
connection string without printing it, leaving the others in that secret as they were. Run it again
to rotate (then redeploy):

```bash
bash infra/scripts/neon-role-password.sh usage_writer   # -> neon-api-urls
bash infra/scripts/neon-role-password.sh app_gcp        # -> neon-api-urls
bash infra/scripts/neon-role-password.sh audit_writer   # -> neon-api-urls (M3, after 0006)
bash infra/scripts/neon-role-password.sh indexer        # -> neon-indexer-urls
bash infra/scripts/neon-role-password.sh indexer dev    # -> neon-indexer-urls
```

The secret's container must exist first (the `gcp` stack creates it), and the code that reads it
lands only after the value is in.

| Role | Can | Secret | Read by |
| --- | --- | --- | --- |
| `chatbot_owner` | everything (Neon admin role); migrations only | `neon-owner-urls` | you |
| `usage_writer` | `INSERT` into `llm_usage`, nothing else | `neon-api-urls` | `chatbot-run` |
| `app_gcp` | `SELECT` on `chunks` and `bank.cards`; `EXECUTE` on `bank.block_card` and `bank.open_ticket`, nothing else | `neon-api-urls` | `chatbot-run` |
| `audit_writer` | `INSERT` into `audit_log`, nothing else | `neon-api-urls` | `chatbot-run` |
| `indexer` | `SELECT`, `INSERT`, `UPDATE`, `DELETE` on `chunks`, nothing else | `neon-indexer-urls` | `indexer-ci` |

`indexer-ci` is the knowledge indexing workflow's account (ADR 0007). Google trusts it only for
`.github/workflows/index.yml` running from `main`, through the `workflow` attribute (the token's
`job_workflow_ref`), so no other workflow, branch or pull request can use it. Its email goes in the
Actions secret `GCP_INDEXER_SA` (bootstrap output `indexer_service_account`).

- [x] M1: migrations 0001–0002 applied; `usage_writer` password set (2026-11-01)
- [x] M2: migration 0004 applied (2026-11-02)
- [x] M2: `app_gcp` and `indexer` passwords set; `GCP_INDEXER_SA` added (#84, 2026-11-02)
- [x] M3: migration 0005 (`bank` schema) applied on `main` and `dev`; a test user seeded (2026-11-23)
- [ ] M3: migration 0006 (action functions, `bank.tickets`, `audit_log`) applied on `main` and
  `dev`, then `audit_writer`'s password set. Before the action tools are turned on (below)

### Seed test users' synthetic cards (M3, after 0005)

The card tools read `bank.cards`, which holds synthetic cards only, stored by their last 4 digits.
[`seed_bank.py`](../migrations/seed_bank.py) gives each test user a debit and a credit card.
Rerunning it adds nothing. The user must have signed in on the chat page by email link once.
The script finds their user ID (the token's `sub`) by email and seeds `main`, without printing the
ID or the owner connection string:

```bash
bash infra/scripts/seed-test-user.sh <email> [market]
```

To seed by user ID instead (several at once, or on `dev`), with `MIGRATIONS_DATABASE_URL` set as
above: `uv run python -m migrations.seed_bank --market US <sub> [<sub> ...]`. Never commit subs.

### Turn on the action tools (M3, once, after MFA)

`block_card` and `open_ticket` change a customer's account, so they deploy only after MFA is on every
account that can approve a deploy (#36): the `prod` approval is only as safe as the GitHub login.
Then, in this order:

1. Migration 0006 applied, and `audit_writer`'s password set (above). The API refuses to start with
   the action tools on and no audit log to write to.
2. Set the `gcp` stack's `action_tools = true` in a PR. Its apply sets `ACTION_TOOLS=on` and
   `AUDIT_LOG=neon` on Cloud Run.
3. Check it: sign in on the chat page as a seeded test user, ask to block a card, press
   «Confirmar», open the new sign-in link, and press it again. Then look for the
   `proposed`, `denied`, `confirmed` and `executed` rows in `audit_log` (as the owner).

### Grant the staff claim (M3, per staff user)

Staff read the handoff queue (`GET /v1/handoffs`) with the `staff` custom claim. Only the project
owner sets it, from their machine, never the user. The user signs in on the chat page once, so
their user ID exists; the claim reaches their token at its next refresh or sign-in:

```bash
bash infra/scripts/set-staff.sh <uid>            # grant
bash infra/scripts/set-staff.sh <uid> --remove   # remove
```

### Count the secret versions (when adding a secret)

Secret Manager's free tier covers 6 active versions per billing account, and disabled versions
count, so secrets in other projects on the same account count too. To see this project's number
without reading any values:

```bash
for s in $(gcloud secrets list --project "$GCP_PROJECT_ID" --format='value(name)'); do
  gcloud secrets versions list "$s" --project "$GCP_PROJECT_ID" \
    --filter='state:ENABLED OR state:DISABLED' --format='value(name)'
done | wc -l
```

### Create the Neon `dev` branch (M2, once)

The indexing workflow fills `dev` first, checks it, and only then fills `main`
([ADR 0007](../docs/adr/0007-rag-design.md), #86). After the apply that creates the empty
`neon-owner-urls` and `neon-indexer-urls` secrets, from the repo root:

```bash
bash infra/scripts/neon-bootstrap.sh                   # creates dev from main -> neon-owner-urls
bash infra/scripts/neon-role-password.sh indexer dev   # -> neon-indexer-urls
```

The branch is a copy of `main`, so it already has every migration and role applied there. It has
its own compute at 0.25 CU, which runs only while the workflow does. It keeps its own passwords:
rotating a role on `main` doesn't change it on `dev`. The workflow never resets `dev`, which would
need the Neon API key in CI; indexing is idempotent, so `dev` converges on every run instead.

- [x] M2: `dev` branch created; its owner and `indexer` connection strings stored (#86, 2026-11-02)

## 5. Run the bootstrap stack (locally, once per cloud)

[`infra/terraform/bootstrap/`](terraform/bootstrap/) grows one cloud at a time:

- **M1 (GCP):** a private, versioned state bucket (us-east1, inside Cloud Storage's always-free
  regions) and a Workload Identity Federation pool + provider for GitHub Actions. Two service
  accounts:
  - `tf-plan`: read-only, usable by any workflow run in this repo, so PR checks can plan. It can
    read state but never write it (plans run with `-lock=false`).
  - `tf-apply`: changes infrastructure; usable only by `push` and `workflow_dispatch` runs on
    `main` **in the `prod` GitHub environment**, which requires the owner's approval. Pull
    requests get `refs/pull/N/merge` and jobs without the environment get `none`, so neither can
    impersonate it. It holds service-specific roles (Cloud Run, Artifact Registry, Firestore,
    BigQuery, Service Usage, service accounts), not `editor`, and its IAM admin role is
    conditioned to grant only an allowlist of runtime roles: it can never grant itself owner or
    editor. For Secret Manager it has a custom role that manages secret containers and their
    access but **cannot read or add secret values**; secret access is granted per secret, never
    project-wide. (Any deployer can still reach app secrets indirectly by deploying code; the
    `prod` approval, code review and audit logs are the controls for that.)
  - Data Access audit logs on `sts` and `iam` (which covers the `iamcredentials` API) record every
    CI login.
- **M7:** Azure Entra app registration + federated credentials for this repo
- **M8:** AWS IAM OIDC provider for GitHub + a deploy role trusted only by this repo

Trust is pinned to the **numeric repository and owner IDs**, not the name, so a renamed,
transferred or re-created repo cannot authenticate. Each later addition is a local `plan` +
`apply` of the same stack; existing resources should show no changes.

### First run (GCP, M1)

```bash
cd infra/terraform/bootstrap
cp terraform.tfvars.example terraform.tfvars        # gitignored; fill in the three values
gh api repos/ramirez-ai-labs/spanish-support-chatbot --jq '.id, .owner.id'

# The state bucket doesn't exist yet: use local state for this one run.
printf 'terraform {\n  backend "local" {}\n}\n' > backend_override.tf   # gitignored

terraform init
terraform plan -out bootstrap.tfplan
terraform apply bootstrap.tfplan
```

### Move the state into the bucket

```bash
export TF_STATE_BUCKET="$(terraform output -raw state_bucket)"   # read while state is still local
rm backend_override.tf
terraform init -migrate-state -backend-config="bucket=$TF_STATE_BUCKET"   # answer "yes"
terraform plan                                                     # expect: No changes
rm -f terraform.tfstate terraform.tfstate.backup bootstrap.tfplan  # plan files can hold secrets
```

From then on, every `init` passes `-backend-config="bucket=$TF_STATE_BUCKET"` (add
`TF_STATE_BUCKET` to your `.env`).

### Hand the outputs to CI

They grant nothing on their own, but this repo's Actions logs are public and GitHub masks only
**secrets**, never variables. So they are stored as secrets.

```bash
terraform output -raw state_bucket               | gh secret set TF_STATE_BUCKET
terraform output -raw workload_identity_provider | gh secret set GCP_WIF_PROVIDER
terraform output -raw plan_service_account       | gh secret set GCP_PLAN_SA
terraform output -raw apply_service_account      | gh secret set GCP_APPLY_SA
printf '%s' "$GCP_PROJECT_ID"                 | gh secret set GCP_PROJECT_ID
```

Runs that Dependabot triggers get **no Actions secrets**, only Dependabot secrets, so without these
its PRs fail `tf-plan` at the Google login. Set the same values for Dependabot too. `GCP_APPLY_SA`
is there only so `tf-apply-gate` proves a PR is refused; GCP still never lets a PR act as it. Run
both blocks from `infra/terraform/bootstrap`: anywhere else, `terraform output` prints nothing
without an error, and the secrets are set empty.

```bash
terraform output -raw state_bucket               | gh secret set TF_STATE_BUCKET --app dependabot
terraform output -raw workload_identity_provider | gh secret set GCP_WIF_PROVIDER --app dependabot
terraform output -raw plan_service_account       | gh secret set GCP_PLAN_SA --app dependabot
terraform output -raw apply_service_account      | gh secret set GCP_APPLY_SA --app dependabot
printf '%s' "$GCP_PROJECT_ID"                 | gh secret set GCP_PROJECT_ID --app dependabot
```

### Check the permissions

After any change to this stack, run the read-only permission check (Policy Troubleshooter). It
verifies what each CI account can do, including what it must never do, and exits non-zero on any
mismatch:

```bash
gcloud services enable policytroubleshooter.googleapis.com --project "$GCP_PROJECT_ID"   # once
bash infra/scripts/check-permissions.sh
```

Policy Troubleshooter cannot evaluate the condition that limits which roles `tf-apply` may grant,
so a second test makes real grants. Run **Actions → iam-grant-test → Run workflow** on `main` and
approve `prod`. As `tf-apply`, it creates a throwaway service account, grants it one runtime role
(must succeed), then tries owner, editor, IAM admin, token creator and project-wide secret access
(all must be refused), and deletes the account. It cannot run locally: as the project owner every
grant would succeed, so it would prove nothing.

### Provider lock file

[`.terraform.lock.hcl`](terraform/bootstrap/.terraform.lock.hcl) is committed with hashes for
Windows, macOS (Intel and Apple silicon) and Linux, so `init` gives the same providers
everywhere. After changing a provider version:

```bash
terraform providers lock -platform=windows_amd64 -platform=darwin_amd64 \
  -platform=darwin_arm64 -platform=linux_amd64
```

Then run `terraform init` and `terraform plan` from the other OS to confirm it shows no changes.

- [x] M1: GCP bootstrap applied (2026-10-31)
- [x] M1: state migrated to the bucket; local state and plan files deleted (2026-10-31)
- [ ] M1: clean `plan` from the second OS
- [x] M1: outputs stored as Actions secrets
- [ ] M7: Azure added to bootstrap; outputs stored as Actions secrets
- [ ] M8: AWS added to bootstrap; outputs stored as Actions secrets

## 6. Hand off to CI and lock down

**GitHub settings are code** too, in the bootstrap stack
([`github.tf`](terraform/bootstrap/github.tf)), applied locally with your own GitHub login. That's why
every bootstrap `plan` and `apply` needs `GITHUB_TOKEN` (section 3). CI never manages GitHub
settings, so no repo-admin token ever reaches it.

- **`main` ruleset:** PRs only, squash only, linear history, no force pushes or deletion,
  conversations resolved, and 9 required checks, each pinned to the GitHub Actions app so a status
  with the same name from anywhere else doesn't count. It has no bypass actors, so it binds admins
  too. The older classic branch protection still applies alongside it, until it's removed (#21).
- **`prod` environment:** requires the owner's approval, allows only protected branches, and **admins
  can't bypass it.** Its name is part of the apply account's trust, so renaming it breaks applies
  until the bootstrap stack is updated.
- **Repository:** squash-only merges, branches deleted on merge, secret scanning with push
  protection, Dependabot security updates and vulnerability alerts. `prevent_destroy` and
  `archive_on_destroy` make sure Terraform can never delete the repository.

A change made by hand in GitHub's settings shows up as drift in the next bootstrap `plan`.

**The sign-in config is in the bootstrap stack too.** That's Identity Platform's email-link sign-in
and its authorized domains. Creating it the first time also adds Firebase to the project, which
needs `firebase.projects.update`, and CI isn't given that for a one-time step.

**Running the bootstrap or `gcp` stack locally?** Set a quota project first. With your own login
(Application Default Credentials), the API Keys and Identity Toolkit services need to know which
project to bill the call to; CI's service account doesn't. Run
`export GOOGLE_CLOUD_QUOTA_PROJECT="$GCP_PROJECT_ID"`, or in PowerShell
`$env:GOOGLE_CLOUD_QUOTA_PROJECT = $env:GCP_PROJECT_ID`.

**How infrastructure changes flow** ([`.github/workflows/terraform.yml`](../.github/workflows/terraform.yml)):

| When | Job | Logs in as |
| --- | --- | --- |
| Every PR | `tf-plan`: plan the `gcp` stack (no state lock), and check it **can't** read the `shared` stack's state | `tf-plan` |
| Every PR | `tf-apply-gate`: tries to act as `tf-apply` and **must be refused** | (refused) |
| Every PR | `tf-scan`: Trivy misconfiguration scan; HIGH or CRITICAL fails | none |
| Merge to `main` touching `infra/terraform/gcp/` or the app (`core/`, `adapters/`, `apps/`, `Dockerfile`, dependencies) | `tf-apply-gate-main`: tries `tf-apply` without `prod`, **must be refused** | (refused) |
| Same (or `infra/terraform/shared/`), then **you approve** | `tf-apply`: plan and apply the `shared` stack (Cloudflare; only here, since its token is a `prod` environment secret) and the `gcp` stack, build and push the image, deploy it to Cloud Run, smoke test `/health`, a forged token, a missing bot check, and one streamed answer as the deploy probe | `tf-apply` |

Actions logs are public on this repo, so project-specific values are Actions **secrets**, which GitHub
masks everywhere; variables are never masked.

**Never create secret values through Terraform.** State is readable by the plan account. Terraform
creates secret containers; values are added by hand (Secret Manager) or by CI.

### Add the Gemini key (M1, once)

After the apply that creates the `gemini-api-key` secret, add its value from your `.env`. It is
piped in, so the key never appears in your shell history or on screen:

```bash
# macOS (zsh/bash), from the repo root
set -a; source .env; set +a
printf %s "$GEMINI_API_KEY" | gcloud secrets versions add gemini-api-key \
  --data-file=- --project "$GCP_PROJECT_ID"
gcloud secrets versions list gemini-api-key --project "$GCP_PROJECT_ID"   # one ENABLED version
```

```powershell
# Windows (PowerShell), from the repo root, after loading .env as in section 4. Piping would add a
# newline to the key, so it goes through a temporary file written without one.
$f = New-TemporaryFile
[IO.File]::WriteAllText($f, $env:GEMINI_API_KEY)
gcloud secrets versions add gemini-api-key --data-file=$f --project $env:GCP_PROJECT_ID
Remove-Item $f
gcloud secrets versions list gemini-api-key --project $env:GCP_PROJECT_ID   # one ENABLED version
```

To rotate, add a new version the same way and disable the old one
(`gcloud secrets versions disable <n>`). Only the `chatbot-run` service account can read it.

- [x] M1: Gemini key added to Secret Manager (2026-10-31). Check the length before adding: a
  truncated paste stores a key Gemini rejects with 401

- [x] M1: `gcp` stack plans on PR and applies on merge, with the app deploy (2026-11-01)
- [x] M1: `shared` stack applies on merge after approval (2026-11-01). It has no PR plan: its token is a `prod` environment secret, and tf-plan can't read its state
- [ ] M7: `azure` stack plans on PR and applies on merge
- [ ] M8: `aws` stack plans on PR and applies on merge
- [x] `prod` GitHub environment requires approval (2026-10-31)
- [x] `iam-grant-test` workflow passes: `tf-apply` can grant only the runtime roles (2026-10-31)
- [ ] Weekly scheduled `terraform plan` drift check enabled
- [ ] Local admin sessions logged out or downgraded to read-only — consoles are for looking only

## Not managed by Terraform

| Item | Managed by |
| --- | --- |
| App version rollouts | CI deploy step |
| Database schema | `migrations/` |
| Test users | Seed script |
| Gemini API key value | Pasted once into each cloud's secret store (Secret Manager, Container Apps secrets, SSM) |
| Private vulnerability reporting (for `SECURITY.md`) | Turned on once: `gh api -X PUT repos/<owner>/<repo>/private-vulnerability-reporting`. The GitHub provider (6.13) has no setting for it; move it into `github.tf` when one exists |
