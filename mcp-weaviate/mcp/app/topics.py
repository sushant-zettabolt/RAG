"""What KIND of documents each security group holds — one source of truth for BOTH the
seeded sample content (seed.py) and the tool descriptions an MCP client routes on
(mcp_server.py), so the two can never drift.

The group NAME (UG1..UG4) stays the opaque RBAC identifier: the mount path, the APIM 403
membership check, and the per-server SDK registry are all keyed on it. This file only
enriches the human-facing *description* (and the demo data), never the name — so an agent
can pick the right tool from what it does, not from "call the UG1 tool".

`label`    short human name for the domain.
`blurb`    one clause describing the content, used in the tool description.
`keywords` the routing hint — the kinds of questions this tool should be chosen for.
`docs`     sample chunks seeded into Weaviate so results look real. Only seed.py uses these.
"""

GROUP_TOPICS = {
    "UG1": {
        "label": "Finance",
        "blurb": "company financials — quarterly earnings, revenue and budgets, and the "
                 "expense/reimbursement policy",
        "keywords": "revenue, earnings, quarterly results, budgets, or expense and "
                    "reimbursement rules",
        "docs": [
            "Q2 FY2026 earnings summary: total revenue was $48.2M, up 19% year over year, "
            "driven by a 27% rise in enterprise subscriptions. Gross margin held at 71% and "
            "operating expenses grew to $31.4M on hiring in sales and R&D.",
            "Expense reimbursement policy: employees may expense economy airfare, hotel rooms "
            "up to $250/night, and meals up to $75/day while traveling. Receipts are required "
            "for anything over $25, and claims must be submitted within 30 days.",
            "FY2026 budget allocation: Engineering 42%, Sales & Marketing 31%, G&A 15%, and "
            "Customer Success 12%. The board approved a $2M contingency reserve for the "
            "second half of the year.",
        ],
    },
    "UG2": {
        "label": "Legal",
        "blurb": "contracts, NDAs, vendor agreements, and data-protection compliance",
        "keywords": "contracts, NDAs, vendor agreements, compliance, data processing, or "
                    "other legal matters",
        "docs": [
            "Master vendor agreement terms: net-45 payment, mutual limitation of liability "
            "capped at fees paid in the prior 12 months, and a 90-day termination-for-"
            "convenience clause. Any vendor contract over $50k requires Legal review before "
            "signature.",
            "Standard mutual NDA: confidentiality obligations survive for three years after "
            "disclosure, with carve-outs for information that is public, independently "
            "developed, or lawfully received from a third party. Governing law is Delaware.",
            "Data processing addendum summary: the company acts as a processor for customer "
            "personal data under GDPR Article 28, gives 30 days' notice before adding a "
            "sub-processor, and commits to breach notification within 72 hours.",
        ],
    },
    "UG3": {
        "label": "Engineering",
        "blurb": "the product roadmap, architecture decisions, and the release process",
        "keywords": "the product roadmap, upcoming features, architecture decisions, or how "
                    "releases are shipped",
        "docs": [
            "Product roadmap H2 FY2026: ship multi-region failover in Q3, GA the public API "
            "and SDKs in Q4, and start the search-relevance rework. Mobile offline mode slips "
            "to FY2027 pending design capacity.",
            "Architecture decision ADR-14: put a queue between the API and the indexer so "
            "ingestion is event-driven. This smooths traffic spikes and decouples write "
            "throughput from index latency; synchronous writes were rejected on tail-latency "
            "risk.",
            "Release process: changes merge to main behind feature flags, deploy to staging "
            "automatically, then roll out to production in 10% / 50% / 100% canary stages with "
            "automated rollback if the error rate regresses.",
        ],
    },
    "UG4": {
        "label": "IT & Security Operations",
        "blurb": "production incident postmortems, on-call runbooks, and security operations",
        "keywords": "production incidents, outages, postmortems, on-call runbooks, or "
                    "security operations",
        "docs": [
            "Incident postmortem INC-207: a misconfigured connection pool exhausted database "
            "connections during Tuesday's traffic peak, causing 22 minutes of elevated 500s. "
            "Remediation raised the pool limit and added a saturation alert. No data loss.",
            "On-call runbook — high API latency: check the Jina embedding provider status "
            "first (a common upstream cause), then Weaviate CPU and the replica count. Scale "
            "replicas and open an incident if p95 latency stays above 2s for 10 minutes.",
            "Security operations: quarterly access reviews revoke stale group memberships, "
            "secrets rotate every 90 days through Key Vault, and all admin actions require "
            "MFA. The last review removed 14 dormant accounts.",
        ],
    },
}

# Public, unauthenticated content — anyone (including anonymous callers) may read these.
PUBLIC_DOCS = [
    "Product overview: our platform delivers secure, access-controlled semantic search "
    "over your internal documents, returning role-based results with enterprise SSO.",
    "Pricing: the Team plan is $49 per user per month; Enterprise adds SSO, audit logs, "
    "and priority support at custom pricing. A 14-day free trial is available.",
]
