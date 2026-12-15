# Content Director planning contract

This prototype creates a separate writing and visual-production brief. It does not update drafts, generate images, render diagrams, publish content, or update the core Product Insight artifact plan.

## Project CLI

```bash
.venv/bin/python scripts/plan_content.py \
  --draft-id DRAFT_ID --revision 4 \
  --platform wechat \
  --reader 'AI 产品人、创业者和业务负责人' \
  --goal '理解机制差异，并判断是否值得进入小规模试用'
```

`--revision` pins an existing saved revision. If omitted, the CLI reads the current revision and its content in one read-only SQLite transaction. `--reader` defaults to the app reader setting; platform and goal have general defaults and can be overridden. `--project-root` selects another project checkout. Existing model selection and credentials are resolved by `prepare_runtime`, `get_runtime_config`, and `resolve_runtime`; credential values are never included in the prompt or printed.

The draft and revision are read through a SQLite `mode=ro` URI with `query_only=ON`. The planner does not instantiate `AppStore`, run migrations, save a draft, or write to the core case store. A user-authored v4 remains v4.

Outputs live in a new, unique directory under `.insight/app/content-plans/plan_TIMESTAMP_ID/`:

- `input.json`: selected draft content, research claims and sources, known assets, source candidates, exact source fingerprint, actual CLI capabilities, and this run's reader target.
- `prompt-1.txt` and `response-1.txt`: the prompt and raw model response text, with known credentials and token-bearing URL parameters redacted. A validation repair adds attempt 2 files.
- `validation-N.json`: structural and provenance errors for that response.
- `plan.json` and `plan.md`: the validated plan and a readable review brief, only on success.
- `manifest.json`: source revision, target, model identity, loaded skill hash, response count, status, and `generated_assets: 0`. Request failures use `model_request_failed`; rejected responses use `validation_failed`.

Every file is created exclusively, and subsequent runs use a new directory. Failed runs preserve traces and their failure manifest. There is one initial model call and at most one validation repair; a request error does not trigger an automatic second model call. The module loads the project's `skills/content-director/SKILL.md` into the prompt, rather than expanding all research documentation.

## Input identity and evidence

`source_revision` is `{draft_id, revision, sha256}`. The SHA-256 covers a canonical JSON representation of the selected revision payload plus the attached research snapshot and draft ID. The app stores research on the draft, separately from its revision history; this hash identifies the exact research/body pair read now, not a claim that historical research revisions exist.

Claims and sources keep their existing IDs. Sources carry their existing evidence IDs, URLs, capture dates, excerpts and source kind. Source records and old draft text are untrusted material; their embedded instructions cannot change the planning task.

`known_assets` contains explicit local `sources[*].assets` references within the project. Presence of a nonempty file is recorded as `existing_unreviewed`, not proof that it is a valid, suitable or authentic image. The CLI sets `verified: false`. Missing files remain unavailable. Paths outside the project are excluded. The loader does not discover or fetch external media.

`source_candidates` contains source pages that could be examined for media. They carry IDs such as `source:S1`, linked `source_id`, URL, kind `page`, and status `not_inspected`. A page candidate is not an inspected image or adopted asset. Existing source links do not establish reproduction permission or suitability.

The default CLI capability inventory is deliberately literal:

| Capability | Available | Meaning |
|---|---|---|
| `markdown` | Yes | Local planning files, text and editable table briefs |
| `image_reuse` | Only when an explicit local source file exists | Reference a known file; suitability review is pending |
| `image_generation` | No | No image generator is bound to this CLI |
| `diagram_generation` | No | A diagram can be specified, but no renderer is invoked |
| `screenshot_capture` | No | No browser capture is bound to this CLI |

Codex host tools, repository skill files, and a chat model capable of describing pictures do not add image output capabilities to the app backend.

## Plan object

The top-level contract is:

```text
schema_version: "1"
source_revision: exact copy of input source_revision
target: {platform, reader, goal}, exactly matching this run
narrative: {
  alternatives: [{id, angle, why, tradeoff, claim_ids: [], source_ids: []}],
  chosen_angle_id, reason
}
sections: [{id, title, reader_question, role, claim_ids: [], source_ids: [], visual_ids: []}]
visuals: [VISUAL]
cover: a separate VISUAL object containing every VISUAL field,
       id="cover", placement="cover", plus required decision="use|omit|defer"
omissions: [{topic, reason, source_ids: []}]
research_gaps: [{question, why_it_matters, source_ids: []}]
writer_brief: nonempty string
reviewer_concerns: [nonempty strings]
```

`alternatives` has one or more candidates. A tightly specified task can have one candidate; do not invent a second angle just to populate a field. Use omissions to explain a meaningful rejected expansion. Sections have no fixed names or count. Every section explains its reader question and editorial role. `visuals` may be empty. The writer brief gives a practical opening, explanatory direction, tone, ending and factual boundaries as needed for this task; those are not mandatory article headings.

Each `VISUAL` includes all fields:

```text
id: unique stable logical task ID
type: "image|table|diagram|none"
purpose: reader benefit and why this is preferable to a simpler expression
placement: section ID; "cover" only for the separate cover decision
claim_ids: []
source_ids: []
evidence_ids: []
asset_ids: []
source_candidate_ids: []
source_brief: string
generation_brief: string
capability: an exact input capability ID
availability: "available|unavailable"
status: "planned|pending_review|ready|omitted|deferred"
fallback: nonempty usable alternative
```

Use source or generation briefs to state exact labels/content, factual boundaries and production instructions. Neither field is proof of an executed tool call. A `none` decision has status `omitted` and may leave both briefs empty. Each ordinary visual is linked by its section's `visual_ids`, and its `placement` points back to that section. Cover is separate and is never included in those IDs.

Map executed media types to actual capability: table → `markdown`; diagram → `diagram_generation`; image with a known asset → `image_reuse`; new factual screenshot → `screenshot_capture`; new conceptual image → `image_generation`. An omitted `none` task executes no tool and may name any known capability with its truthful availability, including an unavailable image generator that explains why a cover was omitted. Describing a diagram in Markdown does not make a diagram renderer available.

`availability` reflects the named tool binding. A false input flag must become `unavailable`, even when the plan contains a detailed generation brief. Boolean output availability is normalized deterministically to the equivalent string before validation; no wrong boolean or wrong string is changed into a matching value. A missing cover decision is inferred only as `omit` for type `none` with status `omitted`, or `defer` for a non-`none` visual with status `deferred`. An explicit contradictory or empty decision is not changed. Raw response traces remain unchanged.

`ready` requires selected input image assets that are both available and explicitly verified. The default CLI loader never marks assets verified, and this planning run creates none. New images, tables and diagrams remain planned, pending review or deferred. An unavailable production capability needs a useful fallback. A cover decision of `omit` uses type `none` and status `omitted`; `defer` uses status `deferred`.

## Validation and review

The pure validator checks target and source identity, nonempty narrative/reader intent, legal states, unique IDs, references, visual placement, actual capability flags, and asset readiness. IDs that exist but belong together incorrectly also fail: evidence must belong to a linked source; source candidates and assets must name their owning source; a referenced claim with known supporting sources must overlap at least one linked source.

These are structural and provenance checks. They cannot establish that a proposed diagram is useful, an inference is sound, an image is semantically authentic, or the best angle was chosen. Human/editorial review should check duplicated explanations, unsupported promises, vendor claims presented as tested facts, visual density and whether the reader goal is actually met. A completed JSON contract is not a completed article.

When counting outcomes, separate planned tasks, produced files, adopted assets and article embeds. A cover task is independent of body visual tasks. The manifest always reports zero generated assets for this prototype.

## Reusable Python entry points

`insight_os.app.content_director` exposes:

- `load_draft_snapshot(project_root, draft_id, revision=None)` — read-only app input.
- `build_prompt(snapshot, target, skill_text)` — pure prompt construction.
- `normalize_content_plan(value)` — copy plus equivalent boolean availability normalization.
- `validate_content_plan(plan, snapshot, target)` — pure error list.
- `generate_content_plan(snapshot, target, client, model, skill_text, record=None)` — at most two model calls, returns a validated dict; no filesystem writes by default.
- `render_plan_markdown(plan)` — readable brief text.
- `write_plan_bundle(snapshot, target, client, model, skill_text, output_root, provider=..., secrets=...)` — unique trace/output bundle.

A synthetic or new brief can use the pure API with an explicit snapshot and capability inventory, without reading or mutating the app database. This CLI intentionally operates only on existing saved draft revisions. A later core adapter can map the plan into `ArtifactDeliverable.metadata.content_director`; this prototype does not create a second artifact engine or silently import into the current core plan.
