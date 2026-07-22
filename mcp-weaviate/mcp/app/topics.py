"""What KIND of documents each mount holds — one source of truth for BOTH the seeded
sample content (seed.py) and the tool descriptions an MCP client routes on
(mcp_server.py), so the two can never drift.

The group NAME (UG1..UG4) stays the opaque RBAC identifier: the mount path, the APIM 403
membership check, and the per-server SDK registry are all keyed on it. This file only
enriches the human-facing *description* (and the demo data), never the name — so an agent
can pick the right tool from what it does, not from "call the UG1 tool".

`label`    short human name for the domain.
`blurb`    one clause describing the content, used in the tool description.
`keywords` the routing hint — the kinds of questions this tool should be chosen for.
`examples` two or three verbatim questions this tool is the right answer for. These are
           what actually make an agent route correctly: a model matches a user's phrasing
           against these far more reliably than against an abstract topic list.
`docs`     sample chunks seeded into Weaviate. Only seed.py uses these.

THE CONTRACT: every claim in `blurb`/`keywords`/`examples` must be answerable from that
entry's own `docs`, and nothing in `docs` should belong to another entry's domain. A tool
that advertises what it cannot answer is worse than one that says nothing — the agent
routes to it, gets an empty list, and concludes the data isn't there at all.
"""

# Public, unauthenticated content — anyone (including anonymous callers) may read this.
# Same shape as a group entry so mcp_server.py can generate its tool description exactly
# the same way. Previously this was a bare list of strings with a hand-written tool
# docstring that never mentioned pricing or product facts, so an agent had no reason to
# route "how much does it cost?" here even though the answer was sitting in the index.
PUBLIC_TOPIC = {
    "label": "public product information",
    "blurb": "what the platform does, plans and pricing, the free trial, and support basics",
    "keywords": "the product itself, features, plans, pricing, free trials, or support — "
                "anything a prospective customer or member of the public could ask",
    "examples": [
        "How much does it cost?",
        "What does this product actually do?",
        "Is there a free trial?",
    ],
    # department is deliberately NOT a group name: tests assert public results never carry
    # one, which is what proves the public mount cannot serve internal content.
    "department": "Marketing",
    "docs": [
        "Product overview: our platform delivers secure, access-controlled semantic search "
        "over your internal documents. Results are filtered by the caller's role, so each "
        "person sees only what their team is permitted to read, with enterprise SSO built in.",

        "Pricing: the Team plan costs $49 per user per month and includes semantic search, "
        "up to 25 connected sources, and email support. Enterprise adds SSO, audit logs, "
        "custom retention and priority support at custom pricing — contact sales for a "
        "quote. Annual billing reduces the cost by 15%, and there are no per-query charges.",

        "Free trial: every plan starts with a 14-day free trial covering the full Team "
        "feature set. No credit card is required to start, and trials can be extended once "
        "by request. Data uploaded during a trial is deleted within 30 days if you do not "
        "convert to a paid plan.",

        "Support: Team-plan customers get email support with a one-business-day response "
        "target. Enterprise customers get priority support with a four-hour response target "
        "for urgent issues, a named account contact, and a 99.9% uptime commitment.",

        "Getting started: connect a data source, wait for the initial index to build "
        "(typically under an hour for the first 10,000 documents), then invite your team. "
        "Access rules are inherited from your identity provider's existing groups, so there "
        "is no separate permission model to maintain.",
    ],
}

GROUP_TOPICS = {
    "UG1": {
        "label": "Finance",
        "blurb": "company financials — quarterly earnings, revenue and budgets, and the "
                 "expense/reimbursement policy",
        "keywords": "revenue, earnings, quarterly results, margins, budgets, spending "
                    "approvals, or expense and reimbursement rules",
        "examples": [
            "What was our revenue last quarter?",
            "Can I expense a $300 hotel room?",
            "How much of the budget goes to engineering?",
        ],
        "docs": [
            "Q2 FY2026 earnings summary: total revenue was $48.2M, up 19% year over year, "
            "driven by a 27% rise in enterprise subscriptions. Gross margin held at 71% and "
            "operating expenses grew to $31.4M on hiring in sales and R&D.",

            "Q1 FY2026 earnings summary: total revenue was $44.1M, up 16% year over year. "
            "Gross margin was 70% and operating expenses were $29.8M. Net retention was "
            "112%, and the company ended the quarter with $186M in cash and equivalents.",

            "Expense reimbursement policy: employees may expense economy airfare, hotel rooms "
            "up to $250/night, and meals up to $75/day while traveling. Receipts are required "
            "for anything over $25, and claims must be submitted within 30 days. Anything "
            "above these limits needs written manager approval before the spend.",

            "FY2026 budget allocation: Engineering 42%, Sales & Marketing 31%, G&A 15%, and "
            "Customer Success 12%. The board approved a $2M contingency reserve for the "
            "second half of the year.",

            "Purchase approval thresholds: managers may approve spend up to $5k, directors up "
            "to $25k, and VPs up to $100k. Anything above $100k requires CFO sign-off, and "
            "any new recurring software subscription needs Finance review regardless of size.",

            "Key SaaS metrics, Q2 FY2026: annual recurring revenue reached $192M, gross "
            "revenue churn was 6.1% annualized, and customer acquisition cost payback was "
            "14 months. Enterprise now accounts for 63% of ARR, up from 55% a year ago.",
        ],
    },
    "UG2": {
        "label": "Legal",
        "blurb": "contracts, NDAs, vendor agreements, intellectual property, and "
                 "data-protection compliance",
        "keywords": "contracts, NDAs, vendor agreements, customer SLAs, intellectual "
                    "property, GDPR, data processing, or other legal and compliance matters",
        "examples": [
            "What are the standard payment terms in our vendor contracts?",
            "How long do NDA confidentiality obligations last?",
            "What's our GDPR breach notification commitment?",
        ],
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

            "Customer contract SLA terms: the standard enterprise agreement commits to 99.9% "
            "monthly uptime, with service credits of 10% of monthly fees below 99.9% and 25% "
            "below 99.0%. Scheduled maintenance announced 72 hours ahead is excluded from the "
            "calculation.",

            "Intellectual property policy: all work product created by employees in the scope "
            "of employment is assigned to the company under the signed IP assignment "
            "agreement. Open-source contributions require prior approval, and copyleft "
            "licences (GPL, AGPL) may not be introduced into the product without Legal review.",

            "Approved sub-processor list: cloud hosting and managed database services in the "
            "EU and US, an email delivery provider, and an error-monitoring vendor. Each has "
            "a signed DPA with standard contractual clauses covering international transfers.",
        ],
    },
    "UG3": {
        "label": "Engineering",
        "blurb": "the product roadmap, architecture decisions, the release process, and "
                 "engineering practices",
        "keywords": "the product roadmap, upcoming features, architecture decisions, system "
                    "design, how releases are shipped, or testing practice",
        "examples": [
            "What's on the roadmap for next quarter?",
            "Why did we put a queue in front of the indexer?",
            "How do we roll out a release to production?",
        ],
        "docs": [
            "Product roadmap H2 FY2026: ship multi-region failover in Q3, GA the public API "
            "and SDKs in Q4, and start the search-relevance rework. Mobile offline mode slips "
            "to FY2027 pending design capacity.",

            "Architecture decision ADR-14: put a queue between the API and the indexer so "
            "ingestion is event-driven. This smooths traffic spikes and decouples write "
            "throughput from index latency; synchronous writes were rejected on tail-latency "
            "risk.",

            "Architecture decision ADR-9: use a dedicated vector database rather than a "
            "relational extension for embeddings. The deciding factors were approximate "
            "nearest-neighbour recall at 10M+ vectors and native metadata filtering, which "
            "the RBAC layer depends on to filter results by security group at query time.",

            "Release process: changes merge to main behind feature flags, deploy to staging "
            "automatically, then roll out to production in 10% / 50% / 100% canary stages with "
            "automated rollback if the error rate regresses.",

            "Testing strategy: unit tests run on every pull request and must stay above 80% "
            "line coverage on changed files. Integration tests run against ephemeral "
            "environments nightly, and every release candidate must pass a load test at twice "
            "expected peak throughput before promotion.",

            "Service architecture: a stateless API tier behind the gateway handles auth and "
            "request shaping, an embedding service converts queries to vectors at request "
            "time, and the vector store holds document chunks with their security metadata. "
            "All three scale independently; the API tier is the only component reachable "
            "from outside the network.",
        ],
    },
    "UG4": {
        "label": "IT & Security Operations",
        "blurb": "production incident postmortems, on-call runbooks, access management, and "
                 "security operations",
        "keywords": "production incidents, outages, postmortems, on-call runbooks, alerting, "
                    "access provisioning, backups and disaster recovery, or security operations",
        "examples": [
            "What caused the outage on Tuesday?",
            "What do I check first if API latency spikes?",
            "How often do we rotate secrets?",
        ],
        "docs": [
            "Incident postmortem INC-207: a misconfigured connection pool exhausted database "
            "connections during Tuesday's traffic peak, causing 22 minutes of elevated 500s. "
            "Remediation raised the pool limit and added a saturation alert. No data loss.",

            "Incident postmortem INC-198: an expired TLS certificate on an internal service "
            "caused intermittent failures for 40 minutes before automated renewal was "
            "restored. Root cause was a renewal job silently failing after a permission "
            "change; remediation added alerting on certificate expiry under 14 days.",

            "On-call runbook — high API latency: check the Jina embedding provider status "
            "first (a common upstream cause), then Weaviate CPU and the replica count. Scale "
            "replicas and open an incident if p95 latency stays above 2s for 10 minutes.",

            "On-call escalation policy: the primary on-call acknowledges within 5 minutes; "
            "unacknowledged pages escalate to the secondary after 10 minutes and to the "
            "engineering manager after 20. Any customer-visible outage over 15 minutes "
            "requires a written postmortem within three business days.",

            "Security operations: quarterly access reviews revoke stale group memberships, "
            "secrets rotate every 90 days through Key Vault, and all admin actions require "
            "MFA. The last review removed 14 dormant accounts.",

            "Backup and disaster recovery: the vector store and metadata database are backed "
            "up nightly with 30-day retention, and restores are rehearsed quarterly. The "
            "recovery point objective is 24 hours and the recovery time objective is 4 hours "
            "for a full regional failure.",
        ],
    },
}

# Back-compat: seed.py historically imported a bare list of public strings.
PUBLIC_DOCS = PUBLIC_TOPIC["docs"]
