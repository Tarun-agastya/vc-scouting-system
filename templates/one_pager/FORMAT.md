# GT Hub Startup One-Pager — Format Specification

The canonical spec for the **Matchmaking-Startups** one-pager. Derived from the
blank GT Hub template plus two filled references — **ONOX** (S. 5) and
**Arctory** (S. 4) — cross-checked against each other on 14 Aug 2026.

> **Where the blank template and the filled pages disagree, the filled pages
> win.** The blank template's meta line reads
> `Ort: XXX / Gründungsjahr: XXXX / Teamgröße: XXX`, but both real one-pagers use
> the shorter `Ort: … / Gründung: … / Team: …`. That is the convention.

This exists to be executed, not just read: `schema.yaml` is the data contract,
`data/*.yaml` are real filled examples, and two exporters turn a data file into a
finished page. Adding a startup means writing one YAML file — nothing else.

## Two ways to change a one-pager

Pick whichever suits the change. They are not in conflict: YAML is the source of
truth for *generating* a page, PowerPoint is where a page gets *finished*.

**A — Edit the PowerPoint directly.** For "swap this screenshot", "fix this
sentence", "move that box". No terminal, no Python.

```bash
python3 templates/one_pager/export_pptx.py templates/one_pager/data/ligaro.de.yaml
```

Every text block is a real text box (click and type) and every image is a real
picture (right-click → **Change Picture**). The slide is 16:9, so it pastes
straight into the Matchmaking deck. Opens in PowerPoint, Keynote, LibreOffice and
Google Slides. The section text box has **shrink-on-overflow** enabled, so adding
a sentence scales the type down instead of spilling out of the card.

> Edits made in PowerPoint do **not** flow back into the YAML. If a change should
> survive a re-export — a corrected figure, a better claim — put it in the YAML
> too, or the next generated page will quietly reintroduce the old wording.

**B — Edit the YAML and re-generate.** For content changes you want to keep, and
the path automation will use.

```bash
python3 templates/one_pager/render.py    data/ligaro.de.yaml            # HTML (review / print-to-PDF)
python3 templates/one_pager/render.py    data/*.yaml --embed         # HTML, images inlined, one file
python3 templates/one_pager/export_pptx.py data/*.yaml --combine deck.pptx   # all pages, one deck
python3 templates/one_pager/render.py    data/*.yaml --check         # validate only, write nothing
```

**To swap an image**, drop the new file in `data/assets/<startup>/` and point the
`image:` key at it. Any format Pillow reads works; it is centre-cropped to fill
the frame. Set `placeholder:` instead of `image:` to go back to a labelled empty
box.

---

## 1. Layout — THE GT HUB ONE-PAGER TEMPLATE

> **This is the owner's template (supplied 14 Oct 2026, revised 11 Nov 2026) and
> it is the format.** Every number below was measured from the template image and
> lives in `brand.py`; `render.py` (HTML) and `export_pptx.py` (PowerPoint) both
> read it, so the two cannot drift. It replaced the earlier layout built from the
> style guide alone (lime identity block, rounded corners, GT Hub logo lockup).
>
> **The 11 Nov revision** added a sixth section, *Prestige / Einordnung*, renamed
> section 4 to *Zielgruppe, Kunden & Referenzen*, put a grey dashed frame round
> the card, made the boxes as wide as the card, and added an optional
> *Interner Hinweis* line under the card. A page written before it fails
> `--check` ("missing required section: prestige") until that section is added.

16:9 landscape, 1280 x 720 px (13.333 x 7.5 in), square corners throughout:

```
┌──────────────────────────────────────────────────────────────────┐
│ GT Hub                                    Matchmaking-Startups  N │  header, 1px rule under it
│ 1-Satz Value Proposition / Claim              (purple #7258F8, 46px) │  claim, one line
├╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌┬─────────────────────────────────┤
╎ Startup-Name         ┌────────┐╎ ┌─────────────────────────────┐ │
╎ Ort: … / Gründungsjahr: … /    │╎ │ Visualisierung der Lösung   │ │
╎ Teamgröße: …  (italic) │ Logo   │╎ │ (z.B. Produktübersicht)     │ │
╎ website                └────────┘╎ └─────────────────────────────┘ │
╎ Lösung & Funktionalität          ╎ ┌─────────────────────────────┐ │
╎ Mehrwerte & Leistungen           ╎ │ So funktioniert die Lösung  │ │
╎ USP & Abgrenzung vom Wettbewerb  ╎ │ (z.B. Funktionsumfang / …)  │ │
╎ Zielgruppe, Kunden & Referenzen  ╎ └─────────────────────────────┘ │
╎ Geschäftsmodell                  ╎      two equal boxes            │
╎ Prestige / Einordnung            ╎                                 │
└╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌┘                                 │
│ Interner Hinweis: …  (optional, 9px italic grey)                  │
└──────────────────────────────────────────────────────────────────┘
   white card, 608 x 583, dashed frame       608 x 281 each
```

- **Page** `#F5F5F5`. **Header**: "GT Hub" left; the page label (and number) right;
  a 1px black rule beneath. A lime "ENTWURF" tab at the top centre (where the
  template carries its "TEMPLATE" tab) marks a page that is not yet approved.
- **Claim**: one line of large regular type in the template purple, 46px, shrinking
  (never below 26px) so a longer claim stays on one line, all on one baseline.
- **Left**: a white card in a 1.5px grey (`#9F9F9F`) dashed frame. Name (24px
  bold), then `Ort / Gründungsjahr / Teamgröße` (English: `Location / Founded /
  Team size`) in italic, then the website as a link. The **logo sits in the
  card's top-right corner** (110 x 90, navy `#172C51` frame): the startup's own
  logo on white, or — without one — the template's grey plate with its name.
  Below: the six sections, heading bold and underlined, a paragraph, a blank line.
- **Right**: two equal purple boxes with a 2px dark green (`#315A22`) border. Until
  a picture is chosen each shows its title and the template's example line. A
  picture fills the box, cropped to cover.
- **Under the card** (optional): `internal_note:` prints as one small italic grey
  line, `Interner Hinweis: …` (English `Internal note: …`). The template's example
  is "nicht in der bereitgestellten Pipedrive-Liste enthalten". No note, no line.
- **Type**: Work Sans (bundled, free). The template's headline face, PP Neue
  Machina, is a paid font and is **not** bundled — drop a licensed file at
  `assets/fonts/PPNeueMachina-Regular.woff2` and both outputs use it.
- **Text fitting**: the template shows ~3 short lines per section at 16px; real
  one-pagers carry 30–50 words, so the body type shrinks from 16px (never below
  10px) until all six sections fit the card — measured with the real font
  (`brand.fit_sections`). Text that cannot fit even at 10px **blocks export**
  (`render.validate`): the card clips overflow, and a page with cut-off text
  must not go out. A wrapped meta line pushes the sections down.
- The **final, exported page is German** — the audience is German-speaking
  matchmaking partners. Every one-pager also has an **English twin** for reading
  and sharing internally (see §1a). A page is always entirely one language.

## 1a. Two languages — German final, English twin

Every startup has two files side by side:

```
data/<slug>.de.yaml   lang: de   ← the final version; this is what gets exported
data/<slug>.en.yaml   lang: en   ← translated from the German one
```

- `lang:` decides every piece of fixed page text: section headings, the
  meta line (*Ort / Gründung / Team* vs *Location / Founded / Team*), the
  header label, image-slot labels, and the "not stated" marker (`k. A.` vs
  `n/a`). All of it lives in `i18n.py`; never hard-code a heading elsewhere.
- The YAML **keys** (`loesung`, `mehrwerte`, …) are fixed identifiers and are
  identical in both files. Only the text inside them is translated.
- A file without `lang:` is German (every file before Oct 2026 was).
- `generate.py` always writes both. German is drafted from the deck; English is
  translated from that draft, never drafted separately — two independent drafts
  would pick different facts, and the two pages must say the same thing.
- After editing the German file, bring the English one up to date with
  `python3 templates/one_pager/translate.py data/<slug>.de.yaml --force`
  (or "Update English from Deutsch" on the dashboard). The translation is
  checked for numbers the German version does not contain.
- Images, logo and sources are per file: when you pick the two images, enter
  them in both.

## 1b. GT Hub style guide and your input

**Brand**: the page follows the one-pager template (§1); `brand.py` also holds the
style guide's tokens (241023_GTHub_Styleguide.pdf: colors, the real logo as vector
paths via `tools/extract_logo.py`, the corner-radius rule) for other GT Hub
materials. The template's header uses the plain "GT Hub" label rather than the
logo lockup; the lockup assets stay available in `assets/`.

**Your input beats every source.** The dashboard's "Your input" (or the CLI's
`--location --founded --team-size --notes --logo`) is stored under `manual:`:
the values appear exactly as typed in both languages; `notes` goes to the
model first as `[GT Hub input]`: its facts must appear on the page, and its
instructions (emphasis, tone, what to leave out) are followed, without
inventing facts. Figures from your input are never flagged as unsupported.
Regenerating keeps your input until you change it (`--manual-replace` = take
the fields exactly as given, empty clears).

**Location, founding year and team** come from your input, else the deck,
the website or the web search. Team size may be approximate ("ca. 10",
"11–50" from a company profile), but every number in it must appear in a
source; an estimate no source states is shown to you as an open question,
never printed.

**The startup's logo** comes from your upload, else the website's own markup
(apple-touch-icon, a header image named "logo", a favicon whose file name
looks like an icon), else Clearbit's free lookup — no AI model involved.
A favicon with an arbitrary file name is refused: one site's turned out to be
a photo of rocks.

## 1c. One-pagers from the HubDrive database (no deck)

Pick up to **5 startups** on the One-Pager page ("Create from the HubDrive
database"). Each takes about 1½ minutes (research ~10 s, drafting and
translating ~90 s on gemma4:12b, measured Oct 2026 on Atira, Bliro and REEcover);
they run **one at a time** in the background, each holding the GPU lock the
scouting pipeline uses, so a batch waits for ingestion instead of fighting it.
Five is a ~8-minute batch; parallel runs would only compete for the one GPU and
the ~9 GB the model needs.

**The record is a lead, not a source** — measured on the first three: a news
article as Atira's website, a politician among its founders, no website for
Bliro or REEcover. So `research.py` works from what a one-pager needs:

1. the record's source article, cut to the paragraphs that name the company;
2. the company's own website — homepage, about / team / product pages and the
   **Impressum** (the registered address). Missing? Found from the article's
   links or a search result, but only a domain that *is* the company's name;
3. web searches **only for checklist items still missing** (figures,
   customers, competitors, business model, founding year, team size), up to
   4 per startup, cache and free engine first;
4. anything still missing becomes an open question naming the item.

Third-party pages contribute only the paragraphs naming the company; a
directory profile must be *this* company's (CB Insights' "Atira Hotels" page is
dropped), and another domain built on the same name is another company.
Founding year and team size must appear next to a founding / team word in a
source. Founders and tags from the record are never used.

The tool still never opens the database: the API writes the record to a JSON
file and runs `generate.py --record <file>`, exactly as it hands over a deck.
"Regenerate" re-reads the record, so a corrected record is picked up.

## 1d. Fact integrity (plans/ONE_PAGER_FACT_INTEGRITY_PLAN.md)

Team size, founding year and location are **never taken from the model**.
`facts.py` collects every value every source gives (with kind, URL and the
text around it — stored under `fact_candidates:`), then decides by rule:
your input > the company's own pages / Impressum / deck > LinkedIn > recent
dated news > registers > other pages > investor databases > the HubDrive
record. Job boards never count. When sources disagree, the strongest
source prints only if it clearly outranks the rest (team size gets "ca."),
otherwise the field stays empty — and either way the Facts panel lists every
alternative with "Use this", and **export is blocked until "Facts checked"**.

Figures in the text must appear in a source next to the same thing (a
shared word or unit, across German/English); figures only third parties
give are flagged. Third-party pages must carry an identity anchor (the
company's domain, city, or its own distinctive words) or they are rejected
(`sources_rejected:`). `fact_truth.yaml` + `tools/fact_audit.py` measure
printed facts against what a person knows: the target is **zero wrong**.

## 2. The six sections — fixed, in this order

Never reorder, never rename, never add a seventh. The order is the reading argument:
*what it is → what it's worth → why not a competitor → who buys it → how it earns
→ who is behind it.* (Six since the 11 Nov 2026 template; it was five before.)

| # | Heading (verbatim) | Answers | Target length |
|---|---|---|---|
| 1 | `Lösung & Funktionalität` | What the product is and how it works | 2–3 sentences |
| 2 | `Mehrwerte & Leistungen` | KPIs / performance — **must carry numbers** | 1–2 sentences |
| 3 | `USP & Abgrenzung vom Wettbewerb` | Why not the incumbent or the other startup | 2–3 sentences |
| 4 | `Zielgruppe, Kunden & Referenzen` | Who buys, **plus traction and named reference projects** | 2–3 sentences |
| 5 | `Geschäftsmodell` | How money is made (funding goes in 6) | 1–2 sentences |
| 6 | `Prestige / Einordnung` | Founders' background, history (spin-off of …), successes: funding with named investors, awards, programmes | 1–2 sentences |

English headings: *Solution & Functionality · Benefits & Performance · USP &
Competitive Differentiation · Target Group, Customers & References · Business
Model · Prestige / Background*.

Headings render **bold + underlined**. In the blank template each carries an italic
`→ Erklärung der …` hint; those hints are authoring guidance and are **dropped**
once the section is filled (see the ONOX reference).

## 3. Writing rules

Both reference pages obey all six. Follow them or the pages stop looking like a set.

1. **Claim is a noun phrase, not a sentence.** Product category + the one
   differentiator. No verb, no period, no adjectives like *innovativ*.
   ✅ `Elektrischer Traktor mit Wechselbatterien` (ONOX)
   ✅ `KI-basiertes Shopfloor-Management` (Arctory)
   ❌ `ONOX revolutioniert die Landwirtschaft mit innovativer Technologie`
2. **Numbers live in section 2 and section 4.** A `Mehrwerte` block with no figure
   has failed. ONOX: `11t/a CO2`, `8-Jahres-Vergleich`. Arctory:
   `~2 Applikationen pro Monat pro Fabrik`. Traction is a number or a named
   customer: ONOX `3 Kaufanfragen, über 20 Probefahrten`; Arctory names
   `Venti Oelde` and `ams OSRAM`.
3. **Section 3 names the alternative.** "Nicht nur X, sondern Y" is the house
   construction — Arctory closes with the parenthetical
   `(Kein No-Code-Baukasten, sondern Tailored Apps)`, ONOX with
   `Nicht nur E-Traktor, sondern integriertes Energie- und Fahrzeugkonzept`.
   Naming real competitors and real incumbent workarounds (`Excel-Workarounds`)
   is expected, not rude.
4. **No marketing voice.** Plain declarative German. Delete *führend*,
   *einzigartig* (unless literally proven by a comparison table), *revolutionär*.
   Trailing periods on the body paragraphs are optional — both references drop
   them on some sections; be consistent within a page.
5. **Every claim must be traceable** to the deck or a cited source. This is the
   same rule the ingestion pipeline runs on: evidence, not verdicts. If a fact
   isn't in the source, it does not go on the page — use `k. A.` and flag it.
6. **Meta line is exact:** `Ort: … / Gründung: … / Team: …`. Unknown → `k. A.`,
   never a guess. If the founding year is ambiguous (research start vs. GmbH),
   say which one.

## 4. Image slots

Two, both pulled from the startup's own deck — never stock photography.

| Slot | Purpose | Good source slide | In the references |
|---|---|---|---|
| `visual_solution` (top) | What it looks like / system overview | Solution or hero slide | ONOX: barn-with-PV solution diagram · Arctory: platform-architecture diagram (ERP layer → platform → factory) |
| `visual_how_it_works` (bottom) | How it works / range / variants | Product-breakdown or UI slide | ONOX: three-product breakdown (Traktor / Batteriemodule / Energiemanagement) · Arctory: real product UI screenshot (dashboard + mobile) |

Pattern worth copying: the top box shows **the system in context**, the bottom box
shows **the actual thing you get** — either the product range or a real screenshot.
A screenshot of the working software is the strongest possible bottom box.

In YAML each slot takes either an `image:` path or, when the asset isn't in hand
yet, a `placeholder:` string (a note for the person finishing the page: which files
are the candidates). The page itself shows the template's purple box with its
title and example line, so an unfinished page is obviously unfinished.

## 5. Colors & type

| Token | Value | Use |
|---|---|---|
| Template purple | `#7258F8` | Claim, the two boxes |
| Dark green | `#315A22` | 2px border on the boxes |
| Navy | `#172C51` | 2px border on the logo box |
| Grey | `#A5A5A5` | The no-logo plate |
| Dashed frame | `#9F9F9F` | 1.5px dashed frame round the card |
| Note grey | `#707070` | The `Interner Hinweis` line |
| Page ground | `#F5F5F5` | Slide background |
| Card | `#FFFFFF` | Left card, logo box |
| Ink | `#000000` | Body text, header, rule |
| Draft tab | `#DEF166` | "ENTWURF" tab (the template's lime) |

Sizes at 1280 x 720: claim 46px regular (shrinks to fit), name 24px bold, meta
16px italic, website 12.5px, section heading and body 16px → fitted (§1), box titles
23px → fitted so each stays on one line, header 10.5px bold.

## 6. The generator

`generate.py` turns a pitch deck into a filled-in draft of everything above.

```bash
python3 templates/one_pager/generate.py --deck ~/Desktop/ONOX.pdf  --name ONOX
python3 templates/one_pager/generate.py --deck deck.pptx --name LIGARO --url https://ligaro.org
python3 templates/one_pager/generate.py --deck deck.pdf  --name X --no-llm   # no drafting
```

**Accepts `.pdf` and `.pptx`.** A legacy binary `.ppt` is rejected with an
instruction to re-save — there is no reliable pure-python reader for it.

What it does, in order:
1. Reads the deck slide by slide (`deck.py`), keeping slide numbers so every
   fact stays traceable.
2. Extracts **every** embedded image plus a full-page render per slide into
   `data/assets/<slug>/`, named `slide07_img2.jpg`.
3. Optionally pulls the company website (`--url`) for extra context.
4. Drafts the claim, the meta line and all six sections on the local model
   (`llm.py`), constrained to the deck text.
5. Applies the grounding checks in §8.
6. Fetches the startup's logo (§1b) unless you uploaded one, and keeps a copy
   of the deck in `data/decks/` (gitignored) when run from the dashboard, so
   the draft can be regenerated with new input without a re-upload.
7. Writes `data/<slug>.de.yaml` as `status: draft` with an `open_questions`
   list, then translates it into `data/<slug>.en.yaml` (§1a). `--draft-lang en`
   reverses the direction for an English-only deck; German stays the export.

**It deliberately stops there.** It never picks the two images, never exports,
and never marks anything approved — same staged model as the Review Inbox, for
the same reason: a one-pager is outward-facing.

> A fresh draft **will** fail `render.py --check` if the model could not fill
> everything. That is correct, not a bug: validation gates *export*, not
> drafting.

### Two things it will not do, and why

- **It does not pick the images.** Choosing a good product shot is visual
  judgement. On LIGARO's own material the largest, most prominent assets were
  funder and partner logos (EXIST, Leibniz Universität, Future Greentech
  Incubator); the only real product shot was the poster frame of a site video.
  Anything automatic would have confidently chosen wrong.
- **It does not open the scouting database.** (One-pagers *from* the database
  get the record as a JSON file from the API — §1c.) An earlier version of this
  section proposed pre-filling `name`/`city`/`founded_year` from it. That is now
  forbidden — see §7.

## 7. Isolation contract

The one-pager tooling is **standalone**. It imports nothing from
`processing/`, `ingestion/`, `api/`, `database/`, `vector_db/`, `reasoning/` or
`config/`, opens no database, and writes only inside `templates/one_pager/`.

This is deliberately stricter than `press_monitor/`, the repo's other isolated
subsystem, which imports three project symbols. The one-pager tooling has no
scheduled job and no shared credential, so it needs nothing from the pipeline
at all — and the owner's requirement was explicit: if this breaks, nothing else
may be affected.

| Decision | Reason |
|---|---|
| Own Ollama client (`llm.py`, raw `httpx` to `/api/chat`) rather than `reasoning/qwen_client.py` | Keeps the zero-import line, and sidesteps a real trap: the repo's `venv/` carries `ollama==0.2.1`, whose `chat()` has no `think` parameter and only accepts `format: Literal['','json']`. A raw POST has no such coupling. |
| Config from `os.environ`, not `config.settings` | `OLLAMA_BASE_URL` (default `http://localhost:11434`), `ONEPAGER_MODEL` (default `qwen2.5:7b-instruct`), `ONEPAGER_TIMEOUT` (75s). |
| No launchd job, no scheduler | Human-triggered only. Nothing fires unattended, so nothing fails unattended. |
| Enforced by `tests/test_one_pager_isolation.py` | An AST scan, not an import — it passes with Ollama, Postgres and Qdrant all down, which is when isolation matters most. |

**The one shared resource is the local Ollama server**, and the cost is honest:
a separate process does not share `QwenClient`'s single-worker semaphore, so
running the generator during an ingestion sweep makes both slower. It cannot
produce wrong data — only a slow run.

Failure model — only an unreadable deck is fatal:

| Condition | Behaviour |
|---|---|
| Deck missing / unreadable / legacy `.ppt` | Clear error, exit 1 |
| Ollama down, busy, or timing out | Sections left empty, reason in `open_questions`, YAML still written, exit 0 |
| `--url` unreachable | Warn, continue from the deck alone |
| No images extractable | Placeholders kept, flagged |
| Number in the draft not in the deck | Flagged in `open_questions`, never silently deleted |
| Target YAML exists | Refuses without `--force` |

## 8. Grounding — what the generator will and will not check

Follows the discipline in `reasoning/qwen_client.py::_ground_startup` (mirrored,
not imported): *gate only what is both fabrication-prone and checkable; never
gate paraphrase, because nulling a correct paraphrase is worse than leaving a
wrong one.*

- **The six sections are paraphrase → never auto-nulled.** Rewriting the deck's
  message in GT Hub's voice is the entire job.
- **Numbers inside them are checkable → verified.** Every figure in drafted prose
  must appear in the deck text, compared digits-only so `95.861` and `95861`
  don't read as different. A number with no counterpart is **flagged, not
  deleted** — `Mehrwerte` is *required* to carry a real figure, so a silent strip
  would leave a page that looks finished but isn't.
  *This is not theoretical:* on the first live run, from a deck stating
  `121.300 EUR` and `95.861 EUR`, the model wrote *"25.439 EUR gesenkt"* —
  arithmetic it did itself, correct but stated nowhere in the source.
- **Meta-line fields are checked the same way** and fall back to `k. A.` rather
  than a guess. This is exactly why Hula Earth's `Team` is `k. A.` today.
- Everything ships `status: draft`. Nothing is auto-approved or auto-exported.
