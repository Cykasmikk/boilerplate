"""Sample knowledge base used by the seed script, the evals and the e2e tests."""

from __future__ import annotations

SAMPLE_DOCUMENTS: tuple[tuple[str, str], ...] = (
    (
        "employee-handbook.md",
        """\
# Employee Handbook

## Leave

### Annual leave
Full time employees receive 25 days of annual leave per calendar year, in addition
to public holidays. Leave is requested in the HR portal at least two weeks ahead.

### Carry over
Up to 5 unused days can be carried over into the next year. Carried over days must
be taken before 31 March.

## Remote work
Employees may work remotely up to three days per week. Tuesday and Thursday are
core collaboration days when teams are expected in the office.

## Expenses
Submit expense reports within 30 days of the purchase, with itemised receipts.
Claims above 500 EUR need approval from a director before the purchase.
""",
    ),
    (
        "security-policy.md",
        """\
# Security Policy

## Credentials
Rotate API keys every 90 days. Never commit secrets to source control; store them
in the secrets manager. Multi factor authentication is mandatory for all staff.

## Incident response
Critical incidents must be acknowledged within 15 minutes and have an incident
commander assigned within 30 minutes. Post incident reviews are published within
five working days.

## Data classification
Customer data is classified as confidential. It may only be processed in approved
regions and must be encrypted in transit and at rest.
""",
    ),
    (
        "product-faq.md",
        """\
# Product FAQ

## What does the platform do?
The platform lets teams build AI agents that use company knowledge and tools, with
human approval for sensitive actions.

## Which model providers are supported?
Anthropic Claude, OpenAI, Azure OpenAI, Amazon Bedrock and any OpenAI compatible
endpoint, including self hosted models for air gapped environments.

## How is usage billed?
Usage is tracked per run, per user and per tenant in tokens and estimated cost.
""",
    ),
)
