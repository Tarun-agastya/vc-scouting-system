# One-Pager Fact Integrity — stop wrong facts reaching the page

> Status: **F1–F7 implemented (7 Oct 2026)** — audit: 0 wrong of 6 checked facts
> (Bliro team "ca. 28" vs truth 30–31 = "close"). Found while building and fixed:
> REEcover's headcount bled in from a startup map (axomap) across "…" snippet cuts;
> "seit/since 2026" read as a founding year; "Amtsgericht München" read as Atira's
> address (it is Gräfelfing); job-board boilerplate ("1,000+ employees") — job
> boards never count; "agent-based" read as a city. Originally proposed 7 Oct 2026. Each phase is self-contained and can be handed
> over on its own. All code lives in `templates/one_pager/` (isolated tool: no
> imports from processing/, ingestion/, api/, database/ …) plus the dashboard
> files named per phase. Run `python3 -m pytest -q` after every phase.

## 1. The incident: Bliro's team size

The page said **Team: 6**. The real figure is **30–31** (owner, 7 Oct 2026).

What the sources actually said (from `.websearch/cache/`, query
"Bliro startup founded founders location team", Tavily, 6 Oct):

| Source | Says | How fresh |
|---|---|---|
| PitchBook profile | "bliro has **6** total employees" | stale snapshot, no date shown |
| LinkedIn company page | "Employees – Now: **28**" | current |
| HubDrive database record | "**1-10**" | extracted from an old listing |
| bliro.io (own site) | nothing about headcount on the pages read | — |

So the information was **in the material**; three sources disagreed, and the
pipeline picked the stalest one without anyone noticing. Step by step:

1. **No conflict detection.** The model saw 6, 28 and 1-10 and chose 6. Nothing
   compared the candidates.
2. **Grounding proves existence, not correctness.** `_supported_team` checks the
   number appears next to "employees" in *some* source. "6 total employees" passes.
   A check that a value exists somewhere can't tell stale from current.
3. **All sources weigh the same.** A PitchBook/CB Insights/Tracxn snapshot (often
   years old for headcount) counts as much as LinkedIn's live count or the
   company's own site. The database record (least reliable) is also in the mix.
4. **No per-fact provenance.** The YAML lists sources for the page, not which
   source each fact came from, so a reviewer can't see that "6" is PitchBook's.
5. **Open questions said nothing.** Team was "covered", so no question was raised.
   A human only had a 1 in 7 chance of noticing.

The same holes apply to every short fact (founding year, location, funding,
customer counts) and to figures inside the sections.

## 2. Principles for the fix

- **Collect, don't trust.** For each fact, gather *every* candidate value with
  its source, then decide by rule — the model only writes prose.
- **Disagreement is a stop sign.** Conflicting sources → the page shows nothing
  (k. A. / n/a) or the authoritative value marked "ca.", and the reviewer sees
  every candidate with its source.
- **Rank sources by authority and freshness**, per kind of fact.
- **Every printed fact carries provenance** in the YAML and in the dashboard.
- **Export needs a human sign-off on facts**, not just on prose.

## 3. Phases

### Phase F1 — Fact candidates with provenance (deterministic, no model)

New module `templates/one_pager/facts.py`.

- `extract_candidates(sources: list[Source]) -> dict[str, list[Candidate]]` for
  `team_size`, `founded`, `location`, `funding_total` (extend later).
  `Source` = `{kind, url, text, date}`; `kind` ∈ `own_site`, `own_imprint`,
  `linkedin`, `registry` (northdata, handelsregister, zefix/moneyhouse),
  `news`, `aggregator` (pitchbook, cbinsights, tracxn, crunchbase, dealroom),
  `database`, `manual`, `deck`.
- Candidate = `{field, value, raw, source_kind, url, snippet (±80 chars), date}`.
- Team patterns: "N employees", "N Mitarbeiter(innen)", "Employees – Now: N",
  "team of N", "N-M employees" (range), "N+". Founded: the existing
  `research.FOUNDED_PATTERN`. Location: Impressum postcode + city, "based in",
  "headquartered in", "mit Sitz in".
- Build `Source` objects in `research.run` from: the record, the article, each
  site page (imprint pages tagged `own_imprint`), each web result (kind from
  domain map), manual input (`manual`). Classify the domain in one table
  `SOURCE_KIND` in `facts.py`.
- **Tests** (`tests/test_one_pager_facts.py`): the three Bliro snippets above
  yield candidates 6 (aggregator), 28 (linkedin), 1–10 (database).

### Phase F2 — Decide by rule; conflicts go to a person

`facts.decide(field, candidates) -> Decision{value|None, confidence, chosen,
alternatives, conflict: bool, reason}`.

- **Authority order** (higher wins), per field:
  - team_size: manual > own_site/own_imprint > linkedin (current) > news (< 12
    months) > registry > aggregator > database
  - founded: manual > own_imprint/registry > own_site > news > aggregator > database
  - location: manual > own_imprint > registry > own_site > linkedin > news > aggregator > database
- **Conflict rule:** two candidates from different sources that disagree beyond
  tolerance (team: ratio > 1.5 or ranges don't overlap; founded: different year;
  location: different city after `norm`) → `conflict=True`.
  - If the top candidate is from tier ≥ linkedin/own_site **and** strictly
    outranks the rest → print it as "ca. N" (team) and still raise an open
    question listing every candidate.
  - Otherwise → print `k. A.`/`n/a` and raise the question.
- Bliro → LinkedIn 28 outranks PitchBook 6 and database 1–10 → page shows
  **"ca. 28"**, open question: *"Team size: sources disagree — LinkedIn 28
  (current), PitchBook 6, database 1–10. Printed 'ca. 28'. Confirm or enter the
  exact number."* That would have caught it.
- Wire into `generate.build_yaml`: meta fields come from `decide()`, **not** from
  the model's JSON. The model's meta values become one more candidate
  (`kind="model"`, lowest authority; never printed alone). Remove
  `_supported_team` / `_supported_founded` once covered.
- YAML gets `facts:` — per field: value, source url, kind, alternatives,
  conflict. Translation copies it unchanged.
- **Tests:** Bliro case → "ca. 28" + conflict question; a single LinkedIn
  "11-50" → "11–50" no conflict; manual always wins; database alone → not
  printed for team (too unreliable), question raised.

### Phase F3 — Claim-level checks for figures in the sections

Figures in prose (e.g. "22 % höhere Conversion") are today only checked as bare
digits.

- For each number in a section, take its sentence; require a source window
  (±120 chars around the same number) that shares ≥1 content keyword with the
  sentence (noun/verb stems, stop-word filtered, de+en). Else flag:
  *"'22 %' — found in a source but not about conversion; check."*
- Numbers found only in `aggregator`/`database` sources get the "third-party,
  check" flag even when present.
- Unit sanity: "%" in prose must match "%"/"Prozent"/"percent" in the source;
  "t"/"Tonnen" likewise; currency symbol must match.
- **Tests:** "6 bis 8 Stunden" supports "6–8 hours saved" but not "6 employees";
  a % without % in the source is flagged.

### Phase F4 — Better source coverage (so the right fact is found)

- `sitereader`: add link hints `facts|fakten|about-us|ueber-uns|who-we-are|karriere|jobs`
  (team counts often sit on careers pages) and follow the **English and German**
  variant of the site (language switcher `/en`, `/de`, `hreflang`). Bliro has a
  `/en/facts` page that was never reached from `/de`.
- Raise `PAGE_CHARS` for imprint/facts pages (short pages truncated today).
- `research`: when `team_size` candidates conflict or come only from
  aggregators, spend at most one extra search: `"{name} linkedin employees"`.
- Freshness: keep Tavily's `published_date` when present; store in `Source.date`;
  F2 discounts news older than 12 months for team/funding.

### Phase F5 — Identity check for every third-party source

Cross-company contamination is the other way wrong facts enter.

- A third-party page is used only if it mentions **two** identity anchors of the
  startup: the name **and** one of (official domain, city, a founder name from
  the own site's team page, a distinctive product word from the own site).
- Otherwise it is dropped from the material and listed under
  `sources_rejected:` with the reason (visible in the dashboard).
- Keep the existing namesake rules (profile slug, look-alike domains).
- **Tests:** "Atira Hotels" page rejected; tech.eu Atira article (mentions
  atira.ai or "industrial sales") accepted.

### Phase F6 — Reviewer sees facts; export needs sign-off

- Dashboard preview: a **Facts** table above the page — field, printed value,
  source (link), kind, alternatives, ⚠ conflict badge. One click "Use this"
  on an alternative sets it as manual input and regenerates (or just patches
  the YAML meta fields without redrafting).
- `render.validate` (export gate): refuse export while any `facts.*.conflict`
  is unresolved, unless `review.facts_confirmed: true` is set (button
  "Facts checked" in the panel).
- PPTX/HTML unchanged.

### Phase F7 — Measure it

- `tests/fixtures/one_pager_truth.yaml`: known-correct facts for the existing
  one-pagers (Bliro team 30–31, founded 2022, München; Atira 2024 München;
  REEcover 2023 Zürich; LIGARO …), filled in by the owner.
- `scripts/onepager_fact_audit.py`: regenerate facts (no model, cached searches
  only) for every one-pager and report printed vs truth: correct / withheld
  (k. A. + question) / **wrong**. Target: zero wrong; withheld is acceptable.
- Run it after every change to `facts.py`, `research.py`, `sitereader.py`.

## 4. Order and size

F1 → F2 (fixes the Bliro class of error; ~1 day) → F5 (contamination) →
F3 (figures in prose) → F4 (coverage) → F6 (UI + gate) → F7 alongside.

## 5. Out of scope

- A second LLM "fact-checking" pass. It costs GPU per page and a local model
  judging itself is not independent; the deterministic rules above are
  checkable and testable. Revisit only if F7 shows prose errors the rules miss.
- Paid data providers (Crunchbase API, LinkedIn API).

## 6. Immediate fix for Bliro (no code)

One-Pager page → Bliro → "Your input" → Team size `ca. 30` → Regenerate.
Manual input beats every source and survives regeneration.
