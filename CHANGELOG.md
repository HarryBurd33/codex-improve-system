# Changelog

## 0.2.1 — 2026-12-13

- Recheck the private decision record after hashing targets. Refuse a changed
  record, a shared hard link and a partly applied or rolled-back target.
- Limit record size and nesting and reject nonfinite numbers. Keep the existing
  fingerprint format and support earlier pending records.
- Add temporary-file tests for these cases, including a decision replaced during
  inspection. The checks are observations. Revalidate at the actual write.

## 0.2.0 — 2026-12-11

- Continue through available chat and turn pages for explicit all-history reviews, with coverage and access limits.
- Accept project-local evidence handoffs while retaining current audit scope and approval checks.
- Add an optional read-only POSIX preflight for exact proposal versions, reviewed scope, approval events, and live target drift. Native review and application remain available without Python.

## 0.1.1 — 2026-10-28

- Bound oversized history reads with a fewer-turn retry, visible-message filtering and explicit truncation/coverage.
- Preserve source-selection limits and unavailable-attachment disclosures; no new connector or runtime script.

## 0.1.0 — 2026-10-28

- Initial on-demand Codex interaction audit with three history scopes and honest coverage.
- Evidence-linked, individually reviewed proposals; inspect existing guidance before adding rules.
- Approval, stale-target verification, private decisions, repeat-run deduplication, and rollback preserving unrelated edits.
- Portable instruction-based package, synthetic examples, and explicit validation limits.
