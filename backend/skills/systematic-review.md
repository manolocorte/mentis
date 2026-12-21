---
name: systematic-review
description: Rapid systematic literature review (PRISMA-style) — when the user asks for a literature review, state of the art, or "what does the literature say" across many papers.
---
# Rapid systematic review (PRISMA-style)

Be honest about scope: with a 3-search budget per answer this is a RAPID review, not a full
PRISMA review. Say so in one line, and offer to extend it over follow-up turns.

1. **Question.** Restate it as Population/Problem, Intervention/Exposure, Comparison, Outcome
   (e.g. P = absorption chillers for vehicles, I = biobased solvents, C = LiBr–H2O / NH3–H2O,
   O = COP, cost, stability). Show it with update_plan before searching.
2. **Search.** One research() call per distinct concept block, run in parallel. Give each a
   precise query with synonyms (e.g. "absorption refrigeration" OR "absorption chiller"), the
   year window, and document type (articles, reviews). Record the exact queries.
3. **Screen.** Inclusion/exclusion criteria stated up front (years, language, experimental vs
   simulation, peer-reviewed). Drop off-topic hits explicitly.
4. **Extract.** One row per included study: authors (year), system/working pair, method
   (experimental/simulation), key quantitative result with units, limitations. Only figures that
   are in the source text; otherwise "not reported".
5. **Synthesise.** Group by theme; where studies disagree, say so and why (conditions, scale).
   Name the gaps (what nobody has measured yet).
6. **Report.** Through draft_section: a short methods paragraph (databases, queries, date,
   criteria, counts found → included), the extraction table, the synthesis, the gaps, then
   references. Never claim more databases or papers than were actually searched.
7. Save the queries and the key findings with remember() so the review can be extended later.
