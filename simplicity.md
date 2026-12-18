# Simplicity goals

Make each boundary responsible for the data it accepts. Keep internal code typed and give every calculation one owner.

1. Use frozen Pydantic records for proxy requests, responses and refusals. Select the record by event and reject invalid records at the log boundary.
2. Read provider usage into typed counts once. Preserve provider details and valid charges, including when optional metadata is missing.
3. Parse a provider payload once per boundary using its declared API. Give the timeline typed events and preserve raw data needed for forwarding and evidence.
4. Build reports from typed fields without reflection or dictionary reconstruction.
5. Resolve a model ID once at input. Keep the provider, name, terms, pricing and effort consistent even for names containing slashes.
6. Use the same task scores, suite scores and paired differences for the command line and dashboard. Count only graded attempts and give shared tasks equal weight.

## Checks and boundaries

Exercise malformed records, concurrent calls, provider metadata, invalid IDs, mixed statuses and sparse comparisons with synthetic tests. Check Python types, formatting, lint, offline suites, the provider contract and the dashboard tests, types, lint, build and synthetic views.

Keep the shell branch, local suites and unrelated repair drafts separate. Preserve existing costs, grading rules, full provider evidence and dashboard behavior. Exclude real runs, task text, checkouts, paid calls, migration and deployment.
