# Evidence policy

## Types

- `fact`: a dated external source directly supports the statement, such as official pricing, documentation, or an announcement.
- `observation`: the agent directly observed a state or interaction in the product interface.
- `experiment`: a defined task was executed with inputs, steps, expected result, observed result, duration, errors, and outcome.
- `inference`: an interpretation based on evidence. Store it as an InsightClaim, never as Evidence.

## Required provenance

For each Evidence object, preserve:

- Stable evidence ID, product ID, case ID, and run ID.
- Kind and capture timestamp.
- Canonical URL and source title when available.
- A short excerpt or direct observation.
- Linked hypothesis/claim IDs in `supports` and `contradicts`.
- Reliability from 0 to 1 and freshness/date context.
- Asset references only when the asset proves this evidence.

Use `schemas/evidence.schema.json` for host-generated evidence.

## Reliability guidance

- 0.90–1.00: direct experiment, primary documentation, or first-party dated data.
- 0.70–0.89: reliable third-party reporting or a clear direct observation.
- 0.50–0.69: useful but incomplete source, partial experiment, or secondary summary.
- Below 0.50: weak lead; do not use alone for a high-confidence claim.

Reliability is not truth probability. It expresses how directly and auditably the stored item supports the linked question.

## Claim rules

- Cite only evidence already in the case store.
- Keep fact, inference, and verdict distinct.
- Preserve source and capture time for price, performance, funding, user count, and other changing numbers.
- Require reliable evidence for high-confidence claims.
- Require independent sources for a high-priority verdict.
- Add contradictory evidence to the claim and lower confidence or add a caveat.
- Reject unknown evidence IDs rather than repairing them with invented content.

## Screenshot rules

Associate every screenshot with an experiment step, observation, or claim. Capture the smallest useful region when possible. Do not add screenshots merely for decoration, and never replace a factual UI screenshot with a generated image.
