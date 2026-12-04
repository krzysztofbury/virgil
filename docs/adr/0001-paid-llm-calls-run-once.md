# 0001: A paid LLM call runs at most once on its own

## Context

Every job kind in `PAID_LLM_JOB_KINDS` (`app/services/llm_jobs.py`) buys an
answer from the configured AI provider. When the request times out or the
provider answers with an API error, the provider may already have accepted the
request and charged for it. The transport failure does not prove a refusal.
A medical PDF extraction is the costliest case: one multimodal call.

## Decision

- A paid job gets one attempt (`PAID_LLM_JOB_MAX_ATTEMPTS = 1`); the worker
  never retries it automatically.
- A timeout or API error raises `LLMCallAmbiguousError` (`app/services/llm.py`,
  `app/services/medical_import.py`), which the job layer turns into
  `AmbiguousJobError`: the job ends as needing attention, not as failed and
  retried.
- An error that proves nothing was bought (a missing key, a rate limit, a
  truncated answer) stays a `ValueError` with a message that names the fix.
- Each unit of paid work has an idempotency key; once its result is published,
  a later run of the same key returns without calling the provider.

## Consequences

- A provider blip leaves a card for the user to retry by hand instead of a
  silent second charge.
- A multi-step purchase (onboarding enrichment) publishes each step on its own,
  so a manual retry buys only the steps still missing.
