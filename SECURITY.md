# Security

The tests in this repository run as ordinary code with the rights of the
account that runs them, from a checkout or in the hosted workflow. Neither
`scripts/ci/min-tests.sh` nor `.github/workflows/ci.yml` sets a separate HOME,
clears the environment or adds a sandbox around them, so review test changes
before running them. Real confinement assertions require the platform sandbox
and fail if that prerequisite does not work.

Offline package tests require no credentials or model calls. Live adapters
have separate trust and credential boundaries; do not include their settings,
ledger databases, transcripts, receipts or provider tokens in this repository.

For a suspected vulnerability, use the repository host's private vulnerability
reporting facility if enabled. If unavailable, ask maintainers for a private
reporting channel without disclosing exploit details or secrets in an issue.
Provide a minimal synthetic reproduction, affected commit and impact. Redact
private paths, logs and artifacts before sharing. No dedicated security contact
or response-time guarantee is asserted here.
