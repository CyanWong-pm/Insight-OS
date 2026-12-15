# Experience policy

## Design a test, not a tour

Extract the official value proposition first. Convert each high-value claim into an observable task with a success condition. Avoid random navigation and broad screenshot collection.

Prefer tests that reveal:

- Time to first value.
- Completion of the core workflow.
- Ability to edit, correct, or recover from mistakes.
- Export, sharing, or downstream integration.
- Product limitations and paid boundaries.

## Experiment record

Store:

- Claim or hypothesis ID.
- Concrete task and input fixture.
- Ordered action/result steps.
- Expected outcome.
- Observed outcome and final result.
- Passed, failed, partial, or blocked status.
- Duration and errors.
- Screenshot references tied to steps.

Do not call a landing-page visit an experiment. If a product could not be tested, record the blocked state and alternative evidence path.

## Browser behavior

Stay within the product and the approved task. Prefer accessibility snapshots and stable roles/labels. Limit retries. When the page becomes ambiguous, checkpoint state before changing strategy.

Use a safe alternative when browser execution fails:

1. Official interactive demo.
2. Official documentation or tutorial.
3. Dated first-party video.
4. Credible third-party walkthrough.

Label alternative evidence honestly; it does not equal firsthand testing.

## Human takeover

Request takeover for OAuth, CAPTCHA, device verification, uncertain authentication state, or a high-risk action. Preserve the session after takeover, then resume the exact experiment rather than restarting the case.
