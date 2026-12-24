# 0004: The AI plan reviewer is advisory and off the approval path

**Status:** accepted (v3)

## Context

Long plans are hard to review, so v3 adds `finops explain`, which can summarise a plan and flag risky items. An LLM on the approval path would make an unpredictable component part of a destructive change.

## Decision

`finops/ai.py` only reads a plan. It verifies the digest if one is given, produces a summary, risk flags and a ranked action list, and returns text. It has no code path to `apply_plan`. It runs fully offline (rule-based), against any OpenAI-compatible endpoint (`temperature: 0`), or a local Ollama model.

## Alternatives considered

- **LLM approves low-risk items automatically**: rejected; it removes the named human from exactly the cases where a confident mistake is most likely.
- **No AI at all**: viable, but reviewers of large plans benefit from a ranked summary.

## Consequences

- The digest, the named approver and the live re-check decide what runs, regardless of what the review says.
- Sending a plan to a hosted model shares resource IDs and account structure with that provider; use `--offline` or Ollama where that matters.
