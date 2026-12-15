# Artifact planning

Plan artifacts only after accepted insights exist. The research question is “what do we know?”; the artifact question is “what best proves and communicates it?”

## Media selection

| Information | Preferred medium |
|---|---|
| Product interface or observed result | Real source/experience screenshot with evidence link |
| Products, plans, or metrics | Comparison table; use a chart only when enough numeric data exists |
| Abstract mechanism or workflow | Generated or programmatic diagram |
| Executive summary | One insight per slide, with linked evidence |
| Durable research archive | Markdown, DOCX, or PDF |
| Daily delivery | A reader-sized brief and a deep-report link; visuals only where they improve understanding |

Use only artifact capabilities available in the current host. Fall back to Markdown rather than inventing a missing tool.

For editorial planning, use [content-director](../../content-director/SKILL.md) to choose the reader promise, narrative and media together. Image counts, section counts and a real screenshot are not universal requirements. Record each visual's explanatory task and evidence; a zero-image brief is valid when it best serves the task. Keep the cover decision separate from inline illustrations.

## Plan contract

Include:

- One story angle anchored in the strongest supported verdict.
- Blocks with purpose and evidence, experiment, or claim inputs.
- Deliverables appropriate to the requested channel.
- A rationale for the selected media mix.

Use `schemas/artifact-plan.schema.json` for host-generated plans.

## Quality gate

- Ensure each factual screenshot points to stored evidence or an experiment.
- Ensure generated diagrams explain abstractions and do not impersonate the real interface.
- Ensure comparison tables use comparable, sourced dimensions.
- Render-check slides, documents, PDFs, and charts before delivery.
- Register each final file with the claims it communicates.
- Revise failed renders; do not silently deliver a broken file.
