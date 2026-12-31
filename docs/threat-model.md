# Threat model

Dec 30, 2026 · @Victor Ramirez · Status: living document, as of `v0.3.0` with MFA on and the action tools live

This document lists the threats this system is designed against, the control for each, and the
test or check that proves the control works. The design doc says how the system works
([§3.2](design.md#32-data-flow-and-trust-boundaries) has the data flows and trust boundaries,
[§5](design.md#5-identity-and-access) identity). The ADRs say why, mainly
[ADR 0008](adr/0008-guardrails-tools-access.md) for guardrails, tools and access. This document
adds a map from threat to control to test, and an honest list of what is still open.

Update it whenever a trust boundary, a tool, an adapter or a cloud is added: M7 (Azure), M8 (AWS)
and M9 (MCP) each add rows.

## Scope and assumptions

- **What's protected:** customers' personal data (names, IDs, card digits, email), the integrity
  of actions on a customer's account, the audit trail, the cloud accounts and the deploy path, and
  the free-tier quotas that keep the system at $0.
- **The data is synthetic.** No real customer, card or ID exists anywhere in the system
  (enforced by a test over `knowledge/`). The controls are built as if it were real, because the
  showcase is how the system *would* run.
- **One owner.** One person holds every admin role. That makes the owner's GitHub and Google
  logins the most valuable target; see [open risks](#open-risks).
- **The model is not a security boundary** (ADR 0008). A message, a retrieved chunk or a tool
  result can carry instructions, so every guarantee below has to hold even if Gemini is fooled.

## Who might attack, and how

| Adversary | Wants to | Reaches the system through |
| --- | --- | --- |
| Anonymous internet visitor | Use up the free quota, get the model to say something harmful, extract the system prompt, attack the page | The public chat page and API |
| Signed-in customer | Read or change *another* customer's cards or tickets, act without step-up | Their own valid token |
| Injected content | Make the model call a tool or leak data, through text that isn't the visitor's message | A retrieved policy chunk, a tool result, an earlier turn in the session |
| Supply chain | Run code in CI or in the image | A dependency, a GitHub Action, a downloaded model file |
| Owner-account takeover | Deploy anything, read secrets | The owner's GitHub or Google login |

## Trust boundaries

| # | Boundary | What crosses it |
| --- | --- | --- |
| B1 | Visitor's device → API (Cloud Run) | Message, market, session ID, Turnstile token, ID token, `traceparent` |
| B2 | API → Gemini (Google AI Studio) | System prompt, policy chunks, the **redacted** message and history |
| B3 | API → our stores (Neon, Firestore, Cloud Logging and Trace) | Query vectors, redacted turns, usage and audit rows, telemetry with no text |
| B4 | API → identity and bot check (Identity Platform, Turnstile) | Tokens to verify; an email address to send a sign-in link to |
| B5 | GitHub → cloud (CI/CD) | Terraform plans and applies, images, deploys, the index workflow |
| B6 | Repo → knowledge base | `knowledge/` docs, through a PR, into Neon `chunks` |

## STRIDE, by boundary

Each threat lists its control and the evidence for it. In the evidence column, `file::test` is a
pytest test, *CI* is a workflow check, and *smoke* is the post-deploy smoke test in
`terraform.yml`.

Status: ✅ controlled and tested · 🟡 controlled, not fully tested or measured · ❌ open, with the
milestone that closes it.

### B1 · Device → API

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Spoofing | Forged or tampered ID token | RS256 only, Google's published keys, issuer, audience, expiry, `auth_time` checked on every call; anything else is a 401 before streaming | `contract/test_identity_provider.py::test_hs256_signed_with_the_public_key_is_rejected`, `::test_unsigned_token_is_rejected`, `::test_signature_from_another_key_is_rejected`; `unit/test_identity.py::test_invalid_token_is_401_before_anything_streams` | ✅ |
| Spoofing | Claiming step-up without a fresh sign-in | Step-up is computed from `auth_time` (≤ 5 min) at confirm time; a token refresh keeps the original `auth_time` | `unit/test_identity.py::test_recent_sign_in_is_step_up_and_older_is_signed_in`; `unit/test_actions.py::test_confirming_without_step_up_is_refused_and_the_action_waits` | ✅ |
| Spoofing | Bots posing as visitors | A fresh, single-use Turnstile token per message and per sign-in link, checked against the page's host; fails closed (503) if Cloudflare is unreachable | `unit/test_bot_check.py::test_turnstile_refusals`, `::test_a_failed_bot_check_is_refused_before_anything_streams`; *smoke*: no token → `403 turnstile_required` | ✅ |
| Spoofing | Abusing the deploy job's bypass | The probe is a Google-signed token only an approved `prod` job can mint; it stays anonymous, and a bad probe is a 401 | `unit/test_bot_check.py::test_a_forged_probe_is_rejected`, `::test_a_bad_deploy_probe_is_401_not_a_bypass` | ✅ |
| Tampering | Using someone else's session | A session belongs to its owner's `sub` and its market; anyone else starts a new one, with nothing said about why | `unit/test_sessions.py::test_anyone_else_is_refused`, `::test_a_malformed_id_never_reaches_the_store` | ✅ |
| Tampering | Typed text posing as an earlier answer or as sources | History goes to the model as separate turns, never pasted into the question | `unit/test_chat_sessions.py::test_the_next_turn_gets_the_last_one_as_its_own_message` | ✅ |
| Repudiation | A customer denies confirming an action | Append-only `audit_log`: who (`sub`), what, when, decision, with the `confirmed` row written before the action runs | `contract/test_actions_schema.py::test_the_audit_log_is_append_only_for_the_audit_role`; `unit/test_actions.py::test_an_action_whose_confirmation_cannot_be_audited_never_runs` | ✅ |
| Info disclosure | XSS steals the tokens in `sessionStorage` | CSP: scripts only from the page and Turnstile, `default-src 'none'`, `frame-ancestors 'none'`; all text inserted with `textContent` | *smoke*: the page must serve its CSP; `ui/_headers` | 🟡 no automated XSS test |
| Info disclosure | Telling whether another customer's card or action exists | Someone else's card is `card_not_found`, and an unknown action looks the same as another's | `contract/test_card_store.py::test_another_owners_card_cannot_be_blocked_and_looks_missing`; `unit/test_actions.py::test_an_unknown_action_or_session_looks_the_same` | ✅ |
| Denial of service | Using up the Gemini free quota or the instance | Turnstile per message; at most 5 model calls and 30,000 input tokens an answer, 150,000 a conversation; one instance, 20 concurrent requests; no billing on the key's project | `unit/test_agent.py::test_the_loop_stops_at_the_step_cap`, `::test_the_loop_stops_once_the_input_token_budget_is_spent`; `unit/test_handoff.py::test_past_the_token_cap_the_model_is_not_called_and_a_person_is_offered` | ❌ per-visitor rate limits: M5 |
| Elevation | An anonymous caller reaches a tool | Tools are offered by tier, and the tier is checked again where each tool runs | `unit/test_agent.py::test_an_anonymous_caller_is_offered_no_tools_and_gets_one_call`; `unit/test_tools.py::test_tool_kind_sets_its_tier` | ✅ |
| Elevation | A customer reads the staff queue | Only the `staff` claim, read only when literally `true`, set by the owner's script | `unit/test_handoff.py::test_customers_cannot_read_the_queue`; `contract/test_identity_provider.py::test_the_staff_claim_is_read_only_when_it_is_literally_true`; *smoke*: anonymous → `403 staff_only` | ✅ |

### B2 · API → Gemini

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Info disclosure | Personal data reaches a provider that may train on free-tier prompts | Presidio redacts the message right after the token check, before retrieval and the model; every market's IDs checked by their check digits; fails closed; a cloud deploy without a detector won't start | `unit/test_redaction_api.py::test_the_model_and_the_query_vector_get_the_redacted_text`, `::test_a_detector_failure_refuses_the_message_before_the_model`, `::test_a_cloud_deploy_without_a_detector_refuses_to_start`; `contract/test_pii_detector.py` | 🟡 miss rate not measured (2 of 34 hard cases got through in #128): M4 PII set |
| Info disclosure | The model writes personal data into the answer | The answer is scanned as it streams, with a 64-character hold-back; matches and repeated placeholders become «[dato protegido]» | `unit/test_redaction_api.py::test_an_address_the_model_writes_never_reaches_the_page_even_split_in_two`, `::test_an_output_scan_failure_ends_the_answer_without_the_held_back_text` | ✅ |
| Info disclosure | The model sees a token | The token stops at the API; tools get `caller.sub`, never a token | `unit/test_identity.py::test_valid_token_streams_and_never_reaches_the_model` | ✅ |
| Tampering | Harmful output | Gemini's filters at the strictest threshold; a block becomes a Spanish refusal, recorded by category, never with the text | `unit/test_safety.py::test_every_category_uses_the_strictest_threshold`, `::test_the_api_answers_a_block_with_a_refusal` | 🟡 violence is refused by the model, not the filter: M4 safety set (#65) |
| Denial of service | The provider is busy (503, 429) | One retry before the first chunk; «Reintentar» on the page | `unit/test_gemini.py::test_a_busy_model_is_retried_once_before_the_first_chunk` | ✅ |

### B3 · API → our stores

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Tampering | The app writes bank tables directly | `app_gcp` can only read cards and execute two `security definer` functions that change the named owner's rows only | `contract/test_actions_schema.py::test_the_api_still_cannot_write_bank_tables_directly`, `::test_a_sub_is_matched_exactly_never_as_a_pattern` | ✅ |
| Tampering | Rewriting the audit trail | `audit_writer` can only `INSERT`; no app role can read, update or delete it; check constraints keep text and full numbers out | `contract/test_actions_schema.py::test_the_audit_log_is_append_only_for_the_audit_role`, `::test_other_app_roles_cannot_touch_the_audit_log`, `::test_the_audit_log_refuses_values_outside_its_shape` | ✅ |
| Info disclosure | Retrieval returns another market's policy | Every query filters by market, with HNSW iterative scans so the filter can't leave too few | `contract/test_knowledge_store.py::test_results_never_come_from_another_market`, `::test_another_markets_exact_match_is_still_excluded` | ✅ |
| Info disclosure | Personal data in logs, spans or usage rows | No request-body logging; telemetry gets sizes, timings and reason codes; redaction logged by type, never value | `unit/test_redaction_api.py::test_redaction_is_logged_by_type_never_by_value`; `unit/test_usage.py::test_the_record_never_holds_message_text`; `unit/test_identity.py::test_rejections_log_the_reason_never_the_token` | ✅ |
| Info disclosure | Raw values in stored sessions | Sessions hold redacted turns and an HMAC per placeholder value, under a key derived from the secret store's master key | `unit/test_sessions.py::test_a_saved_session_never_holds_the_value`, `::test_a_saved_session_never_holds_a_key` | ✅ |
| Info disclosure | Full card numbers leak | `bank.cards` stores only the last 4 digits, so no full number exists | `contract/test_bank_schema.py::test_the_table_refuses_values_outside_its_shape`, `::test_the_api_role_reads_cards_but_cannot_change_them` | ✅ |
| Elevation | One role does another's job | One Neon role per consumer: `indexer` writes `chunks` only, `app_gcp` reads, `usage_writer` and `audit_writer` insert only | `contract/test_knowledge_store.py::test_the_app_role_can_only_read_chunks`; `migrations/grants.py` | ✅ |

### B4 · API → identity and bot check

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Spoofing | The public browser key used to send sign-in emails in bulk | The key is restricted to completing a sign-in and refreshing, from the page's origin; only the API sends links, behind Turnstile, as a role that can only send them | *smoke*: Google must refuse the browser key's direct send | ✅ |
| Denial of service | Bulk sign-in emails use up the shared sender's limits | Turnstile on `/v1/sign-in-link` | *smoke*: no token → `403 turnstile_required` | ❌ per-visitor cap: M5 |
| Denial of service | Identity keys or Turnstile unreachable | Fails closed: 503, nothing streams | `unit/test_identity.py::test_unreachable_keys_are_503_and_never_stream` | ✅ |

### B5 · GitHub → cloud (CI/CD)

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Spoofing | A PR or branch acts as the deploy account | Keyless Workload Identity Federation; Google trusts the apply account only for `main` in the approval-gated `prod` environment | *CI*: `tf-apply-gate` (a PR must be refused) and `tf-apply-gate-main` (`main` outside `prod` must be refused) | ✅ |
| Tampering | Merging around the checks | A `main` ruleset with 9 required checks pinned to the GitHub Actions app; squash merges only; the `prod` approval admins can't bypass, all as Terraform | `infra/terraform/bootstrap/github.tf` | ✅ |
| Tampering | A compromised Action or dependency | Actions pinned by SHA; `uv.lock`; Dependabot; CodeQL; Trivy on the image and on Terraform; the e5 files pinned by revision and checksum, and a download that doesn't match is never kept | *CI*: `codeql`, `image`, `tf-scan`; `unit/test_e5_pins.py` | ✅ |
| Info disclosure | Secrets in the repo, logs or Terraform state | Secret scanning with push protection; values never created through Terraform; Actions **secrets** only (masked); plans publish only counts; the plan account can't read the stack holding provider-stored secrets | *CI*: `tf-plan`'s state check (the plan account must be refused); GitHub secret scanning | ✅ |
| Elevation | The apply account grants itself more | It may grant only a fixed list of runtime roles | *CI*: `iam-grant-test` tries the forbidden grants | ✅ |
| Elevation | Takeover of the owner's account | MFA on GitHub (an authenticator app, no SMS; the org requires 2FA), Google, Cloudflare and Neon, so the `prod` approval needs a second factor | #36; the org's `two_factor_requirement_enabled` | 🟡 GitHub checked through the API; the other three reported by the owner |

### B6 · Repo → knowledge base

| STRIDE | Threat | Control | Evidence | Status |
| --- | --- | --- | --- | --- |
| Tampering | A poisoned policy doc (wrong policy, or instructions to the model) | Docs change only through a reviewed PR; the index workflow runs as `indexer`, from `index.yml` on `main` only, through Neon `dev` and its checks before `main` | *CI*: the smoke set on every PR; `index.yml` checks; `unit/test_index_checks.py`; `unit/test_injection.py::test_a_poisoned_chunk_reaches_the_model_only_as_a_source_never_as_instructions` | 🟡 instructions in a chunk can't act (LLM01 below); a wrong policy relies on PR review |
| Info disclosure | Real personal data committed into a doc | A test fails on anything shaped like a real card, ID, email or phone number | `unit/test_knowledge.py::test_doc_contains_no_real_data_shapes`, `::test_the_data_check_catches_real_shapes` | ✅ |

## OWASP Top 10 for LLM applications (2025)

| Risk | How this system handles it | Status |
| --- | --- | --- |
| **LLM01 Prompt injection** | The model can't confirm anything: an action becomes a proposal, confirmed only by the customer's button after step-up, with a summary written by the server. Typing «sí» confirms nothing. Tool descriptions are fixed in code; tool results go back as function responses, never into the system prompt | ✅ direct (`unit/test_actions_api.py::test_typing_yes_confirms_nothing`, `unit/test_agent.py::test_an_action_never_runs_from_the_loop_even_with_step_up`). ✅ indirect, end to end through the API with a model that obeys the injection: from a poisoned chunk (`unit/test_injection.py::test_an_injected_action_on_the_callers_own_card_is_only_proposed_even_with_step_up`, `::test_an_injected_action_on_another_customers_card_proposes_nothing`, `::test_injected_arguments_cannot_choose_the_owner_or_mark_it_confirmed`, `::test_text_shaped_like_an_event_cannot_forge_a_confirmation`) and from a tool result (`::test_a_compromised_tool_result_cannot_make_the_model_act_on_another_customer`) |
| **LLM02 Sensitive information disclosure** | Redaction both ways, masked tool results, no text in telemetry, per-market retrieval, ownership on every tool | 🟡 the miss rate is measured in M4 |
| **LLM03 Supply chain** | Pinned Actions, lock file, pinned model checksums, Dependabot, CodeQL, Trivy | ✅ |
| **LLM04 Data and model poisoning** | No fine-tuning; the knowledge base changes only by reviewed PR, checked on `dev` before `main`; a poisoned chunk's instructions can't act (LLM01) | 🟡 see B6 |
| **LLM05 Improper output handling** | Output never runs as code: the page inserts it with `textContent` under a strict CSP; the output scan runs before anything is sent | ✅ |
| **LLM06 Excessive agency** | Three tools; anonymous callers get none; actions need step-up and a button; database functions change only the owner's rows; a step cap of 5; the actions turned on only after MFA | ✅ |
| **LLM07 System prompt leakage** | The system prompt holds no secrets, keys or other customers' data, so leaking it reveals only behaviour (and it's in the public repo) | ✅ by design |
| **LLM08 Vector and embedding weaknesses** | Every query filters by market; the app role only reads `chunks`; queries are embedded from redacted text | ✅ |
| **LLM09 Misinformation** | Answers come from the market's policy chunks with sources shown; "I don't know" plus a person when sources are missing | ❌ groundedness measured and gated: M4 |
| **LLM10 Unbounded consumption** | Token caps per answer and per conversation, a step cap, one instance, Turnstile, no billing on the key's project | 🟡 per-visitor rate limits and budgets: M5 |

## Open risks

Ordered by what closes first. Each has an owner (the project owner) and a milestone.

| Risk | Why it matters | Closes in |
| --- | --- | --- |
| PII miss rate unknown | Hard cases are tested; a rate across a labelled set isn't | M4 |
| Violence relies on the model's refusal | Gemini has no violence category | M4 (#65) |
| No per-visitor rate limits | One visitor with many Turnstile solves could use up the shared quota | M5 |
| No alerts or runbook | A failure is visible in Cloud Logging, but nobody is told | M5 |
| No automated XSS test | The CSP and `textContent` are the controls; neither has a test that tries a payload | M5 |

**Accepted for a demo:** Gemini's free tier may use prompts to improve Google's products (so all
data is synthetic and messages are redacted first); one shared Neon database for every cloud;
one owner holding every admin role. The case study (M6) describes what a production deployment
would change.

## How to report a vulnerability

See [SECURITY.md](../SECURITY.md).
