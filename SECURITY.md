# Security policy

This is a public portfolio project: a Spanish-language support assistant for a **fictional** bank.
Every customer, card, ID and document in it is synthetic. It's still built and run as if the data
were real, so security reports are welcome and taken seriously.

## Reporting a vulnerability

Please report privately, through GitHub's
[**Report a vulnerability**](https://github.com/ramirez-ai-labs/spanish-support-chatbot/security/advisories/new)
form (the repo's Security tab). Don't open a public issue, PR or discussion for a vulnerability.

Include what you found, how to reproduce it, and what an attacker could do with it. Use only
synthetic data in your report.

What to expect:

- an acknowledgement within 3 days
- an assessment within 7 days, saying whether it will be fixed and roughly when
- credit in the fix's release notes, if you'd like it

There's no bug bounty: it's a one-person, $0 project.

## In scope

- this repository: the API, the chat page, the indexing pipeline, the Terraform and the workflows
- the live demo at https://spanish-support-chatbot.pages.dev and the API it calls
- for example: reading or changing another user's data, acting without step-up, getting the
  model to run or confirm an action, personal data reaching the model or a log, bypassing the bot
  check, or a path from a pull request to the cloud accounts

## Out of scope

- denial of service or load testing against the live demo: it runs on free tiers with one
  instance, so it's easy to slow down and that shows nothing new
- model output alone (a wrong or odd answer, the system prompt, which is in this repo anyway),
  unless it leads to one of the issues above
- findings in Google, Cloudflare, Neon or GitHub themselves: report those to them
- social engineering, and anything that needs access to the owner's accounts or devices

## Testing rules

- Test only with accounts you created and synthetic data. Never use real personal data.
- Don't try to access other users' data beyond the minimum needed to show the issue.
- Stop and report as soon as you've shown the issue.

## How the system is secured

The [threat model](docs/threat-model.md) lists each threat, its control and the test that proves
it, plus the risks that are still open. The [design doc](docs/design.md) covers identity, data
flows and trust boundaries.
