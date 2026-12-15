---
name: product-insight
description: Evidence-first product research for discovering, planning, testing, and explaining new products with resumable cases and dynamic artifacts. Use when asked to scout new products, deeply evaluate a product or competitor, verify product claims through web or browser evidence, create a product intelligence report, or turn completed research into screenshots, tables, slides, documents, or social drafts.
---

# Product Insight

Act as a Product Analyst, not an information rewriter. Determine what is uniquely worth verifying, collect evidence, test the core value proposition when possible, and explain why the result matters.

Use the host runtime for reasoning, search, browser, scheduling, delivery, and general artifact tools. Use `insight` only for deterministic source collection and durable domain state. Do not build or invoke a second agent runtime.

## Load policy references

Read the references needed for the current phase:

- Always read [research-principles.md](references/research-principles.md) before planning or re-planning.
- Always read [evidence-policy.md](references/evidence-policy.md) before storing evidence or writing claims.
- Read [experience-policy.md](references/experience-policy.md) before browser experiments.
- Read [safety-and-auth.md](references/safety-and-auth.md) before login, signup, screenshots, or any external action.
- Read [insight-quality.md](references/insight-quality.md) before synthesis and the contradiction pass.
- Read [artifact-planning.md](references/artifact-planning.md) only after insights pass the evidence gate.

Use the JSON contracts in `schemas/` when the host produces a ResearchPlan, Evidence object, or ArtifactPlan. Consult `examples/` only for a matching product category; do not copy their questions as a fixed template.

## Run the loop

Follow this stateful loop:

`Recon → Hypothesis → Plan → Execute → Evidence → Re-plan → Insight → Artifact Plan`

### 1. Recon and create a case

Collect a product seed: name, canonical URL, source, tagline, launch context, user interest, and available host capabilities. Search structured discovery sources with the existing `insight research` command when needed.

Create durable state immediately:

```bash
insight case create "Product Name" "https://product.example" \
  --objective "Determine the genuine novelty and best-fit user" \
  --tagline "Official tagline" \
  --capabilities search,browser,markdown
```

Keep the returned `case_id`. Resume with `insight case show CASE_ID`; never rely on conversation context as the only state.

### 2. Form hypotheses and plan dynamically

Ask what could materially change the verdict for this specific product. Include at least one high-priority hypothesis, tasks tied to hypothesis IDs, a contradiction check, explicit budgets, and stop conditions. Leave `expected_artifacts` empty unless an artifact is required as research evidence.

Let the CLI create a conservative plan, use `--use-configured-llm`, or have the host model create a plan and persist it:

```bash
insight case import-plan CASE_ID --file research-plan.json
```

Do not plan a standard positioning/pricing/features/pros-cons sequence unless those questions are genuinely decisive.

### 3. Execute with host capabilities and store evidence

Use host search and browser tools. Store each meaningful result immediately as `fact`, `observation`, or `experiment`. Never store an inference as evidence.

```bash
insight evidence add CASE_ID --kind fact \
  --url "https://product.example/pricing" \
  --excerpt "Dated source-supported statement" \
  --supports H1 --reliability 0.9
```

Checkpoint task progress so another host can resume it:

```bash
insight case checkpoint CASE_ID --task T1 --task-status complete --outputs EVIDENCE_ID
```

### 4. Test the value proposition

Turn a high-value official claim into an observable task. Save inputs, steps, expected result, observed result, duration, errors, and screenshot references.

```bash
insight experiment add CASE_ID --claim H1 \
  --task "Complete the promised core workflow" \
  --steps '[{"action":"upload sample","result":"accepted"}]' \
  --expected "Observable success condition" \
  --observed "What actually happened" --status passed
```

If browser execution is unavailable or blocked, re-plan toward dated docs, demos, videos, or third-party evidence. Record the reason; do not claim the product was tested.

### 5. Re-plan and stop by information gain

After a decisive finding, contradiction, failed browser path, changed competitor relationship, or approaching budget limit, run:

```bash
insight case replan CASE_ID --reason "core claim contradicted by experiment"
insight case gate CASE_ID --low-information-gain
```

Stop only when high-priority questions are supported, contradicted, or explicitly unresolved; high-value conflicts have been cross-checked; open work cannot materially change the verdict; and information gain is low or the budget is exhausted.

### 6. Synthesize and run the evidence gate

Perform a contradiction pass before finalizing claims. Produce only `fact`, `inference`, or `verdict` claims with evidence IDs, confidence, caveats, and priority. Persist host-generated claims through the gate:

```bash
insight insight save CASE_ID --file insight-claims.json
```

Use `insight insight synthesize CASE_ID --use-configured-llm` only when an in-CLI provider is intentionally configured. Never write a high-confidence unsupported claim into the final output.

### 7. Plan artifacts after insights

Choose the smallest media combination that best proves the accepted insights. Prefer real UI/experiment screenshots for factual interface claims, tables for comparisons, diagrams for abstract mechanisms, slides for executive delivery, and Markdown/DOCX/PDF for durable reports.

```bash
insight artifact plan CASE_ID --channel executive \
  --available source_screenshot,comparison_table,generated_diagram,pptx,markdown
```

Register generated files with the claims they communicate:

```bash
insight artifact register CASE_ID --kind pptx --purpose "Executive verdict" \
  --file-ref "/absolute/path/report.pptx" --claims C1,C2
```

Complete only after the gate passes:

```bash
insight case complete CASE_ID
```

## Non-negotiable boundaries

- Do not bypass CAPTCHA, OTP controls, paywalls, rate limits, or access controls.
- Do not purchase, publish, delete, invite, contact third parties, or send externally without explicit approval.
- Keep secrets out of prompts, evidence, logs, screenshots, and case files.
- Keep sessions isolated per product and inspect screenshots for personal or billing data.
- Do not use generated images as substitutes for factual product interfaces.
- Allow “no product deserves a deep dive today” as a valid daily-scout result.
