# Spanish Support Chatbot — Roadmap & Milestones

Oct 30, 2026 · @Victor Ramirez · Re-planned Dec 30, 2026: M4 to M6 after M3 ran late, M5 split around the gate, M7 to M9 a week later

## Goal

Ship one live, end-to-end Spanish support chatbot on GCP by January 10, 2027, then build the same system natively on Azure and AWS by February 14, and expose it to staff copilots through MCP servers by February 28.

- **What it proves:** full system design and delivery: online and offline paths, identity, guardrails, evals, observability, cost, and scale tradeoffs.
- **Constraint:** $0 to run. Free tiers only, synthetic customer data only, Gemini free tier as the LLM on every cloud.
- **Portability:** one shared knowledge layer on Neon; the cloud-specific runtime sits behind adapters.
- **Pace:** evenings and weekends, 8 to 10 hours a week; something runs at the end of every session.
- **Scenario:** a bank serving Spanish speakers, in the US or any Spanish-speaking country, wants a Spanish support assistant that answers from policy docs, takes simple actions, and hands off to a human when unsure.

## Requirements

Twelve requirements, each owned by a milestone. The scale and latency numbers are design targets for the scenario, tested with a load test.

| Requirement | Target | Delivered in |
| --- | --- | --- |
| Answer from docs | Right market's policy (e.g., US, MX, CO, SV, PE, ES), with sources shown; handles regional Spanish | M2 |
| Take actions | Card status, block card, open ticket; actions need confirmation | M3 |
| Human handoff | On low confidence, repeated questions, or frustration | M3 |
| Identity | Anonymous, signed-in and step-up tiers; JWT checked on every call; tools check ownership | M1, M3 |
| Privacy | No PII reaches the model, including each market's ID numbers (SSN, CURP, cédula, DUI, DNI) | M3 |
| Cost visibility | Tokens per call by cloud, model and purpose; shadow-cost dashboard | M1, M5 |
| Observability | One trace from browser to model; time to first token measured | M1, M5 |
| Quality gate | A worse prompt, model or index fails CI | M4 |
| Scale | 50k conversations a day; answers start in under 3 seconds | M5 |
| Cost to run | $0 on free tiers | All |
| Portability | Same app on GCP, Azure and AWS; only adapters change | M7, M8 |
| MCP access | Knowledge, ops data and bank tools available to staff copilots over MCP, with the same identity, ownership checks and audit trail | M1 (port), M9 |

## Architecture decisions

The client, model, guardrails, orchestration and knowledge layers are shared; identity, serving, sessions, telemetry and secrets are native to each cloud behind adapters.

| Layer | GCP | Azure | AWS |
| --- | --- | --- | --- |
| Client | Cloudflare Pages + Turnstile + Web Analytics (shared) | Same | Same |
| Identity | Firebase Auth | Entra External ID | Cognito user pools |
| Step-up | Email one-time code or re-login, checked via `auth_time` (shared rule) | Same | Same |
| API / serving | Cloud Run, us-east4 | Container Apps, East US | Lambda (container image in ECR) + Web Adapter for streaming, us-east-1 |
| Guardrails | Presidio (shared) | Presidio + optional Content Safety | Presidio |
| Orchestration | Python agent controller (shared) | Same | Same |
| Model | Gemini Flash free tier + e5-small in the container (shared) | Same | Same |
| Knowledge | Neon pgvector, AWS US East 1, read-only role per cloud (shared) | Same | Same |
| Sessions | Firestore | Cosmos DB (provisioned) | DynamoDB (provisioned) |
| Traces and logs | OpenTelemetry → Cloud Trace + Logging | OpenTelemetry → Application Insights | OpenTelemetry → CloudWatch + X-Ray |
| Cost data | BigQuery + central `llm_usage` in Neon | Log Analytics + Neon | CloudWatch + Neon |
| Secrets | Secret Manager | Container Apps secrets | SSM Parameter Store |
| Deploy | GitHub Actions + Workload Identity Federation | GitHub Actions + federated credentials | GitHub Actions + IAM OIDC role |
| Tools and MCP | ToolProvider port; tools in-process for customers; MCP servers on Cloud Run (streamable HTTP) for staff (shared design) | Same | Same |

**Cost design:** the `LLMProvider` adapter records input, output, cached and thinking tokens plus `purpose` and `prompt_parts` on every call. Cost is computed at query time from a dated `model_prices` table, so free-tier usage also shows a production "shadow cost".

## Engineering standards

One monorepo, one SDLC and one infrastructure tool for all three clouds, set up in M0 and M1 so every later milestone follows them automatically.

### Repo structure

A single public monorepo in `ramirez-ai-labs`. The shared core never imports a cloud SDK (enforced by `import-linter` in CI), and each cloud image installs only its own extras.

```
spanish-support-chatbot/
├── core/                  # cloud-free: orchestration, guardrails, retrieval, prompts
│   └── ports.py           # LLMProvider, IdentityProvider, SessionStore, ...
├── adapters/
│   ├── shared/            # Gemini, Neon pgvector, Presidio, e5
│   ├── gcp/               # Firebase Auth, Firestore, Cloud Trace, Secret Manager
│   ├── azure/             # Entra External ID, Cosmos DB, App Insights
│   └── aws/               # Cognito, DynamoDB, CloudWatch/X-Ray, SSM
├── apps/                  # thin entry points: gcp-cloudrun, azure-containerapps, aws-lambda
├── ui/                    # Cloudflare Pages chat UI
├── indexing/              # offline pipeline into Neon
├── migrations/            # SQL schema: chunks, llm_usage, model_prices
├── evals/                 # per-market test sets, metrics, security tests
├── infra/terraform/       # bootstrap, modules, stacks
├── tests/                 # unit, contract (one suite every adapter passes), integration
├── docs/                  # roadmap.md, design.md, adr/, build-log.md, friction-log.md
├── .github/workflows/     # ci, deploy-gcp, deploy-azure, deploy-aws, index, eval, drift
├── docker-compose.yml     # local API + Postgres with pgvector + mock LLM
└── pyproject.toml         # extras: [gcp], [azure], [aws]
```

Existing lab repos stay separate; their eval code is installed from pinned git tags.

### SDLC

| Area | Standard | Tooling (free) |
| --- | --- | --- |
| Planning | Milestone = GitHub milestone; task = issue | GitHub Issues + Projects |
| Decisions | One ADR per major choice | `docs/adr/` |
| Branching | Trunk-based; short branches; PR into protected `main` | Branch protection |
| Commits and versions | Conventional commits; a semver tag per milestone (`v0.1.0` = M1) | Generated release notes |
| Review | PR template with checklist; self-review plus an AI review pass | `.github/pull_request_template.md` |
| Testing | Unit, adapter contract, integration, post-deploy smoke tests | pytest, GitHub Actions |
| Quality gates | Lint, type check, tests, import rules and the eval gate must pass to merge | Ruff, mypy, import-linter |
| Security | Secret, dependency, code and image scanning | Secret scanning, Dependabot, CodeQL, Trivy |
| Containers | One slim multi-stage image per cloud, models baked in | Docker; Kubernetes out of scope (see ADR) |
| Deploy and rollback | Deploy from CI only; roll back by shifting traffic to the last good revision | Cloud Run revisions, Container Apps revisions, Lambda aliases |
| Done | Tests pass, docs updated, demo clip recorded, issue closed | PR checklist |

### Infrastructure as code

Everything is Terraform, applied by CI; the web consoles are for looking only.

1. **Manual, once:** accounts, billing, the Gemini key in AI Studio, AWS credit activities. Documented in `infra/BOOTSTRAP.md`.
2. **Bootstrap Terraform, run locally once:** a private, versioned GCS state bucket and keyless GitHub OIDC trust, GCP first in M1; Azure and AWS are added in M7 and M8.
3. **Main Terraform, run by CI:** separate stacks with their own state: `shared` (GitHub, Cloudflare), `gcp`, `azure`, `aws`, each with `dev` and `prod` variables. Neon is scripted instead ([ADR 0006](adr/0006-neon-outside-terraform.md)).

- PRs run `terraform plan` with a read-only account and publish only the plan counts in the job summary, never the full plan: the repo and its Actions logs are public. Merging runs `apply` and the deploy in one job, after approval in the `prod` environment.
- A weekly scheduled plan catches drift from manual console changes.
- Not in Terraform: app version rollouts (CI deploy step), database schema (`migrations/`), test users (seed script), the Gemini key's value (pasted once into each secret store), and Neon: the project from a checked-in script, roles and grants from SQL migrations ([ADR 0006](adr/0006-neon-outside-terraform.md)).

## Milestones at a glance

&#91;embedded content: roadmap · 9 milestones, 1 gate\]

M0 to M6 build the GCP showcase; the January 10 gate is the point where it's demo-ready for interviews. M7 and M8 rebuild it natively on Azure and AWS, sharing the same knowledge layer; M9 exposes it to staff copilots over MCP.

## Milestone tasks

Working rule: something runs every day. Design the whole system up front, build the thinnest slice that works, then add infrastructure only when the next slice needs it. Each session ends with the bot still working and one small change merged. Identity, telemetry and cost tracking start in M1, not at the end.

### M0 · Setup (Nov 2–8)

Done when: accounts are safe, the repo has its guardrails, and a local chatbot answers in Spanish through Gemini. Kept small on purpose: a few evenings.

**Demo:** start the stack with Docker Compose, ask "¿Cómo bloqueo mi tarjeta?" and get a streamed Spanish answer on your laptop.

- [x] Day 1: $1 budget alert on the GCP billing account and $1 spend caps on Cloud Run and the Gemini API; tag everything `project=showcase` (MFA moved to M1; Azure and AWS budgets to M7 and M8)
- [x] Day 1: GCP projects `chatbot-demo` (billing on) and `chatbot-gemini` (no billing); Gemini API key; start `infra/BOOTSTRAP.md` for manual steps
- [x] Day 1: monorepo `spanish-support-chatbot` in `ramirez-ai-labs` with Apache 2.0 license, `.gitignore`, `.env.example` and the folder skeleton, merged through your first PR
- [x] Day 2: local chatbot: minimal FastAPI `/v1/chat` streaming from Gemini behind the `LLMProvider` port, run with `docker compose`
- [x] Day 2: one-page test UI (or curl) that shows the streamed answer
- [x] Day 3: SDLC basics: branch protection on `main`, PR template, conventional commits, GitHub milestones M0 to M9
- [x] Day 3: basic CI: Ruff, mypy, pytest, `import-linter` as required checks; secret scanning and Dependabot on
- [x] Day 3: first ADRs: monorepo, shared Neon, Gemini on every cloud, serverless containers instead of Kubernetes, "something runs every day"

### M1 · Design doc and walking skeleton on GCP (Nov 9–15)

Done when: a deployed page answers a Spanish question through Gemini, the API rejects invalid tokens, every call produces a trace and a usage event, and CI deploys on push.

**Demo:** ask in Spanish and get a streamed answer; sign in and show the token check, the trace and the token count for that call.

- [x] Bootstrap Terraform run locally, GCP only: GCS state bucket and GitHub OIDC trust for GCP
- [x] `shared` Terraform stack via CI: Cloudflare Pages and Turnstile. GitHub settings moved to the bootstrap stack (#21), since they guard CI itself. The Neon project in AWS US East 1 comes from `infra/scripts/neon-bootstrap.sh`, and its roles and grants from SQL migrations ([ADR 0006](adr/0006-neon-outside-terraform.md)): `usage_writer` in M1 (#20); `indexer`, `app_gcp`, pgvector and the `dev` branch come with M2 indexing
- [x] `gcp` Terraform stack: Cloud Run service, Artifact Registry, Secret Manager. Firestore moved to M3 with sessions, BigQuery to M5 with turn-level logs (usage events live in Neon); the budget stays manual
- [x] Deploy the M0 local chatbot to Cloud Run first, then add the pieces below one per session
- [x] `docs/design.md`: requirements, layered diagram with the identity layer, first tradeoffs table
- [x] Slim multi-stage Docker image with a size budget; Trivy image and CodeQL scans in CI. Models are baked in when first used: e5 in M2 (#50), Presidio in M3 (#51)
- [x] Firebase Auth email sign-in: email link through Identity Platform (#63); JWT validation behind the `IdentityProvider` adapter, and no token = anonymous tier (#18)
- [x] `ToolProvider` port in `core/` with an in-process adapter, so tools can later move behind MCP without changing the agent
- [x] Contract test suite started: every adapter for a port must pass the same tests
- [x] Chat UI on Cloudflare Pages: streaming, `traceparent` header, Turnstile (Web Analytics moved to M5, #64)
- [x] OpenTelemetry in the API, exporting to Cloud Trace and Cloud Logging
- [x] `migrations/` for `llm_usage` and `model_prices`; usage event in `LLMProvider` with tokens, model, `purpose`, `prompt_parts`, latency; async write
- [x] CI deploy via Workload Identity Federation, post-deploy smoke test
- [x] Tag `v0.1.0` (2026-11-01)
- [x] Tag `v0.1.1` (2026-11-01): email-link sign-in sent by the API behind Turnstile, with the page's browser key limited to completing sign-in (#63, #72); GitHub settings as code (#21); a fresh Turnstile token per send; a Neon reconnect after idle

### M2 · RAG and indexing pipeline (Nov 16–29)

Done when: answers cite the right market's policy chunk, starting with four markets: the US (Spanish speakers), Mexico, El Salvador and Spain. The design is [ADR 0007](adr/0007-rag-design.md).

**Demo:** the same question as a US customer and a Mexican customer gets different answers, each with sources.

- MFA on GitHub and Google, then Neon and Cloudflare: moved to M3 (#36)
- [x] 20 to 40 synthetic Spanish FAQ and policy docs, tagged by market or all: 28 docs in `knowledge/`, six topics in each of US, MX, SV and ES plus four for all (#82); the market list is config (`knowledge/markets.yaml`), so adding a country is data, not code
- [x] Indexing job in GitHub Actions: chunk by headings, metadata, e5 `passage:` embeddings, upsert by content hash; only new or changed chunks are embedded (#85)
- [x] Index into the Neon `dev` branch first; promote to `main` only after checks pass: the store matches the docs, every market has chunks, and 20 smoke questions find their doc (#86)
- [x] pgvector table plus HNSW index (#92); market filter on every query, enforced by the `KnowledgeStore` port and proven by its contract suite (#87); the market comes from a UI selector (#89), and from the user's profile in M3; the API refuses a message without one (#113)
- [x] e5 embedder in the API container with the `query:` prefix, baked into the image at build time (#50); citations shown under each answer in the UI (#89)
- [x] Tag `v0.2.0` (2026-11-03): answers from each market's policy with sources, for US, MX, SV and ES

### M3 · Guardrails, agent and access control (Nov 30–Dec 13)

Done when: the bot redacts PII, takes one confirmed action only for a step-up-verified account owner, and hands off when unsure.

**Demo:** a typed SSN is redacted; blocking a card is refused when anonymous and allowed after step-up.

- [x] Content safety: Gemini's filters at the strictest threshold for hate, sexual, harassment and dangerous content; a block becomes a polite refusal and is recorded by category, never with the text. Violent requests are refused by the model, not the filter: an input classifier is decided with the M4 safety set (#65)
- [x] Presidio with a Spanish model and ID patterns per market (US SSN, Mexico CURP, Colombia cédula, El Salvador DUI, Peru DNI), added as markets are added; the model is baked into the image at build time (#51). Live: `es_core_news_md`, US SSN and ITIN, Mexico's CURP and CLABE, El Salvador's DUI and Spain's NIF and NIE, each of ours checked by its check digit; Colombia and Peru come with their markets
- [x] PII handling: redact right after the token check; no request-body logging and no message text on spans before redaction; consistent placeholders for names (`<PERSON_1>`); scan model output too. Live and failing closed on both sides: the message before anything reads it, and the answer as it streams (pattern recognizers, a 64-character hold-back, «[dato protegido]»). Placeholders are numbered per conversation, by HMAC under a key derived from the secret store's master key
- [x] Tools return masked data only (e.g., card ending 4417), never full numbers: `bank.cards` stores only the last 4 digits (migration 0005), so no full number exists
- [x] Log redaction events by type, never the value: a `chat.redaction` span and one `pii_redacted` log line, with types and counts only
- [x] Agent controller: step cap of 5, per-conversation token cap, tool allowlist, confirmation before actions. The step cap, the allowlist (only offered tools run, and the loop never confirms an action), a token cap per answer (30,000 input tokens across its calls) and one per conversation (150,000, past which the model isn't called and a person is offered); an action the model asks for becomes a proposal the customer confirms with a button. Per-user budgets are M5's
- [x] Fast path: no-tool questions get one model call and stream; the tool loop runs only when needed; no separate router model call
- [x] Parallel pre-work after the token check: redaction and session load together (the load runs in a thread beside the NER), then the query embedding, from the redacted text ([ADR 0008](adr/0008-guardrails-tools-access.md): its vector goes to Neon)
- [x] Lean prompts: 3 to 5 chunks, trimmed history, compact system prompt kept identical at the start for prompt caching; Gemini thinking off on the hot path. Live: the top 4 chunks, the last 6 turns, a fixed system prompt, and thinking at Gemini 3's minimum level (it ignores a zero budget)
- [x] Mock tools: `check_card_status`, `block_card`, `open_ticket`, on synthetic data in Neon's `bank` schema. The actions run as database functions that change only the caller's own card or ticket (migration 0006); a ticket stores a topic from a fixed list, never free text. Live: `check_card_status`; the actions turn on with `action_tools` after MFA (#36)
- [x] Tiered access: anonymous = policy answers; signed in = read-only tools; step-up = action tools. Anonymous callers get no tools; signed-in callers are offered every tool, so they can propose an action, and the tier is checked again where it runs
- [x] Tools check scope and ownership against the user's `sub`; the LLM never sees tokens. `check_card_status` reads only the verified caller's cards, so another customer's card is simply not found
- [x] Step-up via email one-time code or re-login, enforced by `auth_time` within 5 minutes: the button answers `403 step_up_required`, the page emails a fresh sign-in link, and the same pending action can be confirmed after it
- [x] Staff role for the handoff queue via Firebase custom claims: `staff`, set by `infra/scripts/set-staff.sh`, never self-service
- [x] Audit log of every action: who, what, when, decision. `audit_log` in Neon, written by the insert-only `audit_writer`: one row per state change (proposed, confirmed, declined, expired, denied, executed, failed), with masked targets and a hash of the arguments; the `confirmed` row is written before the action runs, or it doesn't run
- [x] Human-handoff rule: low retrieval score, repeated question or frustration, plus asking for a person and the token caps. No model call decides it; a signed-in customer's button puts the redacted transcript in a Firestore staff queue
- [x] Firestore sessions keyed to `sub`, with random IDs and a 30-day TTL. The database comes first, in Terraform. Firestore's TTL policies have no free usage, so an expired session is refused on read, and saving a new session deletes up to 5 expired ones ([ADR 0008](adr/0008-guardrails-tools-access.md)). Live: the port and its contract suite, the memory and Firestore adapters (#145), and the API and page, with history sent as separate turns
- MFA on GitHub and Google, then Neon and Cloudflare: moved to M4 (#36). The action tools are built and tested but stay off (`action_tools = false`) until it's done, so M3's live demo is redaction, handoff and the read-only card tool; the step-up block-card demo comes with M4
- [x] Tag `v0.3.0` (2026-12-30): redaction, sessions, the agent loop with the card tool, handoff, and the action tools built behind MFA

### M4 · Evaluation and security gate (Dec 30–Jan 5)

Done when: a worse prompt, model or index fails CI, eval cost is tracked separately, and every threat in the threat model points to the control and the test that cover it.

**Demo:** a bad prompt change is blocked by CI; the bakeoff table shows why the model was chosen.

- [x] First: MFA on GitHub and Google (the `prod` approval is only as safe as the GitHub login), then Neon and Cloudflare (#36). Moved from M2, then M3. It gates the action tools: `action_tools = true` (`block_card`, `open_ticket`) only after it's done. Azure and AWS get MFA in M7 and M8. Done Dec 30: an authenticator app with SMS removed on GitHub, and the org requires 2FA; then `action_tools = true`
- [ ] Spanish safety eval set (abuse, racism, sexual, violence, jailbreaks, regional slang, benign look-alikes) in the gate, and an ADR on adding an input classifier (#65)
- [ ] Per-market test sets, about 50 questions each with expected sources, covering regional vocabulary (e.g., celular vs. móvil, cuenta de cheques vs. cuenta corriente)
- [ ] Retrieval metrics from rag-evaluation-lab (pinned git tag): Recall@k, MRR
- [ ] Answer quality via LLM-as-judge from chatbot-evaluation-system (pinned git tag), with a judge model different from the candidates
- [x] Threat model (`docs/threat-model.md`): STRIDE for each trust boundary in the design doc (§3.2) and the OWASP Top 10 for LLM applications, each threat linked to its control and its test. Live: six boundaries, 53 tests cited, and the open risks, each with its milestone (seven, then six once MFA was done)
- [x] `SECURITY.md`: how to report a vulnerability, what's in scope, and that the data is synthetic. GitHub's private vulnerability reporting is on (BOOTSTRAP.md)
- [ ] Security tests: cross-user access, prompt injection against tools (through a retrieved policy chunk and through a tool result, neither of which may run or confirm an action), and PII leaks including tricky cases (SSN with spaces or no dashes, numbers and email addresses written out in words, every market's ID format). Live: cross-user access, and indirect injection end to end (`tests/unit/test_injection.py`, #184), with a model that obeys the injection; the PII set comes with the eval gate
- [ ] Eval calls tagged `purpose=eval` in `llm_usage`
- [ ] CI gate: block merge if scores drop below the last baseline; make it a required check
- [ ] Model bakeoff: free-tier Gemini Flash and Flash-Lite (optionally one or two Bedrock models on AWS credits), same test sets, retrieved chunks and prompt; scored on quality, grounding, tool accuracy, time to first token and shadow cost
- [ ] `eval --model <name>` CI job so the bakeoff reruns whenever a new model ships
- [ ] ADR: chosen model, the cheapest and fastest that clears the quality bar

### M5 · Hardening: limits, alerts and operations (Jan 6–8)

Done when: the bot survives a model outage and abuse, someone is alerted when it breaks, and there is a runbook and a load-test result.

**Demo:** a Gemini 503 retried without the visitor noticing; a visitor over the limit refused politely; the k6 result against the 3-second target.

Re-planned on Dec 30: the hardening a demo and a handoff need comes before the gate; dashboards and performance work moved to M5b, after it.

- [ ] First, pulled forward: retry a Gemini 503 or 429 once, before the first chunk only, so nothing is shown twice; a "Reintentar" button when it still fails (a live 503 on Dec 30 showed the visitor a dead end)
- [ ] Per-user rate limits by tier; Cloud Run max-instance cap
- [ ] Per-user daily token budget by tier
- [ ] Alerts on error rate, on time to first token, and on shadow-cost or token spikes
- [ ] Runbook (`docs/runbook.md`): each alert, what it means, how to check it and how to roll back; plus the known limits
- [ ] k6 load test against a mocked LLM; record p95 latency against the 3-second target

### M6 · Showcase package (Jan 9–10)

Done when: a stranger can understand, run and judge the project from the repo, as a finished engagement: problem, requirements, design, delivery, measured results and handoff.

**Demo:** the 5-minute video, the case study and the design doc; the GCP showcase is live.

- [ ] Case study (`docs/case-study.md`), written as a forward-deployed engagement: the customer problem and constraints, each of the 12 requirements beside its measured result, the key tradeoffs (from the ADRs), what a paid production deployment would change (a model with an SLA, provisioned throughput, per-tenant keys), and the handoff (runbook, alerts, known limits). Azure, AWS and MCP are phase 2: designed, not yet built
- [ ] Final design doc: requirements, diagram, tradeoffs, identity, cost, observability, scaling plan, portability table
- [ ] 5-minute demo video in Spanish and English: identity tiers, a step-up action, the eval gate blocking a worse change, one trace from click to first token
- [ ] Friction log
- [ ] README for a reviewer: what this demonstrates, the architecture diagram, a GIF of the step-up action, the stack, and the quick start
- [ ] Resume bullet, LinkedIn post and Medium article

### M5b · Dashboards and performance (Jan 11–17, after the gate)

Done when: a cost and performance dashboard is live, and cold starts are measured and decided.

**Demo:** the dashboard with cost per conversation and time to first token by stage.

Moved from M5 on Dec 30, so the gate keeps M4 and M6 whole.

- [ ] Cold starts: load e5 and Presidio at startup, quantized ONNX e5, startup CPU boost, warm-up ping that also wakes Neon, one reused HTTP client and DB pool
- [ ] Answer cache for near-identical public policy questions, per market; never for signed-in tool results
- [ ] Early stream event ("Buscando en las políticas…") and citations shown before the answer; no buffering in the stream
- [ ] One OpenTelemetry span per step so time to first token breaks down by stage
- [ ] Turn-level logs to BigQuery: latency, tokens, retrieval scores, handoffs, redaction counts, outcome
- [ ] Looker Studio dashboard: shadow cost per conversation and per resolved conversation, cost by model and purpose, `prompt_parts` breakdown, cache hit rate, p50 and p95 time to first token by stage, redactions by type


### M7 · Azure build (Jan 18–31)

Done when: the same UI talks to an Azure backend with the same answers, auth tiers and cost tracking.

**Demo:** the same UI and answers, now served from Azure.

- [ ] First: MFA on the Azure account and a $1 budget alert; Azure CLI upgraded
- [ ] Add Azure to the Terraform bootstrap: GitHub federated credentials; add the `app_azure` Neon role
- [ ] `azure` Terraform stack: resource group, Container Apps environment, Cosmos DB, Application Insights, budget
- [ ] First session: deploy the existing image to Container Apps with GCP-free adapters stubbed, so something runs on Azure on day one
- [ ] Container Apps in East US, image from GitHub Container Registry, deployed by CI
- [ ] Entra External ID adapter: same JWT checks, roles from app roles
- [ ] Cosmos DB session adapter with provisioned throughput, not serverless
- [ ] Azure adapters pass the shared contract test suite
- [ ] OpenTelemetry to Application Insights; usage events to Log Analytics and Neon
- [ ] Secrets in Container Apps secrets
- [ ] Optional: Content Safety in the guardrails layer
- [ ] ADR and design doc section: what changed on Azure and why

### M8 · AWS build (Feb 1–14)

Done when: the same UI talks to an AWS backend, and one dashboard compares cost and latency across all three clouds.

**Demo:** the same UI on AWS, plus one dashboard comparing cost and latency across all three clouds.

- [ ] First: MFA on the root account; IAM user for daily work with MFA, stop using root; $1 budget alert; AWS CLI upgraded
- [ ] Optional: earn the $100 credit activities, deleting any EC2 instance or database right after
- [ ] Add AWS to the Terraform bootstrap: GitHub IAM OIDC role; add the `app_aws` Neon role
- [ ] `aws` Terraform stack: ECR, Lambda, DynamoDB, Cognito, SSM parameters, budget
- [ ] First session: run the existing image on Lambda with stubbed AWS adapters, so something runs on AWS on day one
- [ ] Lambda from a container image in ECR (the models exceed the zip limit), Web Adapter for streaming, us-east-1
- [ ] Cognito adapter: same JWT checks, roles from `cognito:groups`
- [ ] DynamoDB session adapter with provisioned capacity, not on-demand
- [ ] AWS adapters pass the shared contract test suite
- [ ] OpenTelemetry to CloudWatch and X-Ray; usage events to CloudWatch and Neon
- [ ] Secrets in SSM Parameter Store
- [ ] Cross-cloud dashboard on `llm_usage` in Neon: cost, tokens and latency by cloud
- [ ] Decide before April 30, 2027 whether to upgrade AWS to the Paid plan
- [ ] ADR and design doc section: what changed on AWS and why

### M9 · MCP layer (Feb 15–28)

Done when: staff copilots can search policies, query cost and quality data, and use bank tools over MCP, with the same auth, ownership checks and audit log as the chatbot.

**Demo:** in Claude, a staff user asks "What was cost per conversation by cloud this week?" and "What's our card-replacement policy in Mexico?", and gets answers with citations.

- [ ] Knowledge MCP server (read-only): `search_policies(market, query)` over the shared Neon index, returning chunks with citations
- [ ] Ops MCP server (read-only, staff role): `llm_usage`, eval results and dashboard queries
- [ ] Bank tools MCP server: `check_card_status`, `block_card`, `open_ticket` as an MCP adapter behind the `ToolProvider` port; action tools require step-up
- [ ] OAuth-based MCP authorization reusing the identity layer: same JWT checks, roles and ownership rules
- [ ] Handoff copilot flow: human agents pull the redacted conversation summary and relevant policies over MCP
- [ ] Security: server allowlist, read-only by default, tool descriptions and results treated as untrusted and run through guardrails, every call audited
- [ ] Deploy the servers on Cloud Run with streamable HTTP via Terraform; customer hot path stays in-process
- [ ] Contract tests: in-process and MCP tool adapters pass the same suite
- [ ] ADR and design doc section: why tools sit behind a port, and when MCP versus in-process calls are used

## System design practice (ongoing)

Two timed 45-minute sessions a week, out loud, alongside the build.

Use the same framework every time:

1. Clarify requirements
2. Estimate the numbers
3. Sketch the architecture, split into online and offline paths
4. Design the data flow
5. Cover GenAI concerns: retrieval, guardrails, evaluation, cost, latency
6. List failure modes and fixes
7. Plan the rollout

Prompts, one per week, then repeat:

- [ ] Multilingual support bot for 10M users
- [ ] RAG platform shared by 50 internal teams
- [ ] Ingestion pipeline for 1M PDFs, including scans
- [ ] Eval system that blocks bad prompt or model changes
- [ ] An agent that safely takes actions in a customer's systems

## Risks

| Risk | What happens | Fallback |
| --- | --- | --- |
| Interview lands mid-build | Project isn't finished | Each milestone ends demoable; present what's live plus the design doc |
| Gemini free-tier limits or model changes | 429 errors, or a model leaves the free tier | Retry with backoff; switch to Flash-Lite; provider sits behind an adapter |
| Token use grows unnoticed | Free-tier quota runs out; production estimate balloons | Usage events from M1, token caps, spike alerts, `prompt_parts` breakdown |
| Holiday weeks (M5) | Hardening slips | Push M7 and M8 back a week; never cut M4 or M6. Happened: M3 ran to Dec 30, so M5's dashboards moved after the gate (M5b) and M7 to M9 moved a week |
| Presidio misses a market's ID format | PII reaches the model | A custom pattern per market plus tests in the eval suite |
| Auth gap lets one user reach another's data or tools | Data leak or unauthorized action | Ownership checks in every tool; cross-user tests in the eval suite |
| SMS step-up costs money | Surprise charges | Email one-time codes or TOTP only |
| Shared Neon limits | Three apps exhaust compute or connections | Pooled connections; watch the shared usage page; pause unused projects |
| AWS Free plan ends April 30, 2027 | AWS build stops | Upgrade to the Paid plan before then, or keep AWS as a recorded demo |
| Azure 12-month services expire (Oct 2027) | Charges start | Build only on always-free services |
| MCP tool poisoning or over-broad access | Injected instructions in tool output, or staff tools reaching customer data | Allowlisted servers, read-only by default, guardrails on tool output, same ownership checks and audit log |
