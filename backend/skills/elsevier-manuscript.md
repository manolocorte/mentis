---
name: elsevier-manuscript
description: Structure and front matter of a manuscript for an Elsevier journal (e.g. Applied Thermal Engineering, Energy, Int. J. Refrigeration) — when drafting or assembling a paper for submission.
---
# Elsevier research article

Check the target journal's Guide for Authors for its exact limits; these are the usual ones.

1. **Front matter.**
   - Title: specific, no abbreviations.
   - Highlights: 3–5 bullets, each at most 85 characters including spaces.
   - Abstract: one paragraph, no citations, usually ≤ 250 words (journal-specific): context,
     gap, method, key quantitative results, implication.
   - Keywords: up to about 6, not repeating the title.
   - Nomenclature table (standard in thermal/energy journals): symbols, Greek, subscripts, units.
2. **Body.** Introduction (context → literature → gap → objective/novelty, ending with what the
   paper does); Methodology (system description, model/experiment, assumptions, validation);
   Results and Discussion (figures with units and uncertainty, compared against literature);
   Conclusions (numbered, quantitative, no new results).
3. **End matter.** CRediT author contribution statement; Declaration of competing interest;
   Data availability; Acknowledgements (funding with grant numbers); References in the journal's
   style (numbered for most Elsevier engineering journals).
4. **Process.** Use update_plan with one step per section. Draft section by section through
   draft_section; produce figures with analyze(). Highlights and abstract come LAST, written from
   the finished results.
