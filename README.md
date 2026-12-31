# spanish-support-chatbot

[![ci](https://github.com/ramirez-ai-labs/spanish-support-chatbot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ramirez-ai-labs/spanish-support-chatbot/actions/workflows/ci.yml)
[![codeql](https://github.com/ramirez-ai-labs/spanish-support-chatbot/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/ramirez-ai-labs/spanish-support-chatbot/actions/workflows/codeql.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

**Spanish-language bank support across 4 markets, live on free tiers: 20 of 20 smoke questions
retrieve their own market's policy doc in the top 4, and every market's national IDs are redacted
before the model sees a message.**

A Spanish-language support assistant for a fictional bank serving Spanish speakers in the US,
Latin America and Spain. It answers from each market's policy docs with citations, takes
confirmed actions (card status, block card, open ticket), and hands off to a human when unsure.

The goal is to show full system design, not just a chatbot: identity tiers, PII guardrails, an
eval gate in CI, tracing, cost tracking, and the same app running natively on GCP, Azure and AWS,
all on free tiers with synthetic data only.

**Status:** M3 (guardrails, agent, access) shipped as
[`v0.3.0`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.3.0), on
top of M2's answers from each market's policy docs (US, MX, SV, ES), with sources under each
answer. M4, the eval gate in CI, is next. M3 added:
- personal data redacted before retrieval and the model, and in answers as they stream
- conversations kept in Firestore sessions, one market per conversation
- an agent loop: signed-in customers can ask about their own cards (`check_card_status`), within
  5 model calls and 30,000 input tokens an answer; anonymous callers get no tools
- human handoff with no model call: asking for a person, a repeated question, frustration or no
  sources twice offers a person, and a signed-in customer's button puts the redacted transcript
  in a staff queue
- action tools (`block_card`, `open_ticket`) the model can only propose: the customer confirms
  with a button after step-up (a sign-in in the last 5 minutes), and every step is an
  append-only audit row. Live since MFA went on every account that can approve a deploy (#36)

![Signing in by email link, then a policy answer for El Salvador with its four sources and the trace line](docs/media/sign-in-and-sources.gif)

*Sign-in by email link, then an answer from El Salvador's policy with its sources. The account
card is blurred.*

Try it at https://spanish-support-chatbot.pages.dev:
- **Behind the page:** the chat page on Cloudflare Pages calls the API on Cloud Run.
- **Deploys:** both are deployed from CI after an approval.
- **On every message:**
  - a bot check
  - retrieval from that market's policy chunks in Neon pgvector
  - Gemini's content filters
  - one trace from the browser to the model
  - one usage row with its shadow cost

M3 shipped as
[`v0.3.0`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.3.0),
M2 (retrieval and indexing) as
[`v0.2.0`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.2.0).
M1 shipped as [`v0.1.0`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.1.0),
and M0 (local bot, CI, guardrails) as
[`v0.0.1`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.0.1).
[`v0.1.1`](https://github.com/ramirez-ai-labs/spanish-support-chatbot/releases/tag/v0.1.1) added
optional sign-in by email link, sent by the API behind the same bot check as chat.

## Results so far

Measured while building M2 and M3; the [build log](docs/build-log.md) has the details and the PRs.
The full evaluation quality gate is M4 on the [roadmap](docs/roadmap.md).

| What | Result |
| --- | --- |
| Retrieval smoke set (real model, every PR) | **20 of 20** questions find their doc in the top 4: 19 first, 1 second (a 0.007 near-tie) |
| Market isolation | A contract suite proves no chunk ever comes from another market, against real pgvector |
| Score threshold vs. off-topic questions | Lowest correct match **0.851**, highest off-topic **0.874**: no threshold separates them, so "I don't know" comes from the prompt, not the score |
| First smoke run | Found a real miss: Spain's "Cajeros" section didn't match the Latin American "cajero automático" |
| PII redaction | US SSN and ITIN, Mexico's CURP and CLABE, El Salvador's DUI, Spain's NIF and NIE, each checked by its check digit; fails closed on input and on the streamed answer |
| Model calls per answer | **1** for a question that needs no tool, **2** for a card question, capped at 5 |
| Corpus | 28 synthetic policy docs, **84 chunks**; a re-index with nothing changed embeds 0 |
| One query embedding | ~70 ms on one vCPU (multilingual-e5-small, int8 ONNX, no PyTorch) |

## Run it locally

Needs Docker, or [uv](https://docs.astral.sh/uv/) for the non-Docker path.

```bash
cp .env.example .env            # add GEMINI_API_KEY, or set LLM_PROVIDER=mock to skip it
docker compose up --build
curl -N http://localhost:8000/v1/chat -H 'Content-Type: application/json' \
  -d '{"message": "¿Cómo bloqueo mi tarjeta?", "market": "MX"}'
```

Every message names a market from `GET /v1/markets`. Compose indexes the docs in memory with e5
at startup, so answers come with sources, but a `.env` copied from `.env.example` turns that off
(`EMBEDDER=none`, `KNOWLEDGE_STORE=none`): set them to `e5` and `memory` to keep it.

The reply streams back as server-sent events. Without Docker:
`uv sync && uv run uvicorn --factory apps.api.main:create_app` (load `.env` first).

To use the chat page against the local API, serve [`ui/`](ui/) and open http://localhost:8080:

```bash
python3 -m http.server 8080 -d ui
```

Locally, the bot check is off and the page uses Cloudflare's always-pass test key. The deployed page
is at https://spanish-support-chatbot.pages.dev.

Checks (the same ones CI runs): `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run lint-imports && uv run pytest`.

Every adapter for a port passes the same contract suite in [`tests/contract/`](tests/contract/).
Tests that call a real service, like the Gemini adapter's, are marked `integration`. CI skips
them; run them locally with the key from `.env`: `uv run pytest -m integration`.

## Read the build

New here? In this order:

1. **[Design, §3](docs/design.md#3-architecture):** the target architecture, then what runs
   today and how data flows across each trust boundary.
2. **[Build log](docs/build-log.md):** how it was built, step by step, with the PRs and the
   numbers measured along the way.
3. **[Architecture decisions](docs/adr/README.md):** each major choice, its alternatives and
   its cost.
4. **[Threat model](docs/threat-model.md):** each threat across each trust boundary, the control
   that answers it and the test that proves it, mapped to the OWASP Top 10 for LLM apps, with the
   risks still open.
5. **[Friction log](docs/friction-log.md):** what went wrong, why, and the rule it left behind.
6. **[Design, §8](docs/design.md#8-cost-and-scale):** cost, free tiers, and build vs. buy against
   each cloud's managed services.
7. **[Roadmap](docs/roadmap.md):** what's done and what's next, milestone by milestone.

For running the infrastructure yourself: [infra/BOOTSTRAP.md](infra/BOOTSTRAP.md). To report a
vulnerability: [SECURITY.md](SECURITY.md).

Licensed under [Apache 2.0](LICENSE).
