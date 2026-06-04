# fritzbot ↔ Circex — co-design

How the two tools we control should interoperate. fritzbot is **source-centric**
(ZTF objects saved/scanned on Fritz); Circex is **circular-centric** (structured
extraction of GCN optical circulars). They overlap exactly where the scan
programs live — CNRS-KN/SN, LSST-ZTFReST, and the GRANDMA/GRB followup — because
that work *is* GCN-circular driven (every photometry point carries a GCN ref;
redshift/classification/counterpart relations come from circulars).

Guiding principles:
1. **No duplication.** fritzbot never re-parses GCN text; Circex never re-implements
   Fritz source handling. Each owns its half.
2. **Stable contract over tight coupling.** Agree on a join model + a shared
   enrichment record + a taxonomy crosswalk. Then either tool can evolve behind it.
3. **Right surface for the right consumer.** Scripted enrichment, Claude-reasoning
   enrichment, and decoupled-via-Fritz are three different needs — pick per case.

---

## 1. The join model (the hard part)

The tools key on different identifiers:

| | identifier(s) |
|---|---|
| fritzbot source | `obj_id` (ZTF…), `tns_name` (`AT 2026npz` / `SN 2026ndw`), RA/Dec |
| Circex event | normalized `event_name` (`GRB990123`, GW IDs; sometimes AT names), counterpart relations, localization RA/Dec |

Circex resolves everything through `_normalize_event(name) = re.sub(r"\s+","",name).upper()`.
So the join has three tiers, in priority order:

1. **TNS/AT-name join** — fritzbot passes `normalize(tns_name)` as Circex's
   `event`. Works whenever the optical circular's `event_name` is the AT/SN name.
   Cheapest, exact.
2. **GW/GRB-event join** — for CNRS-KN tied to a trigger: fritzbot passes the
   `gw_event_id` to `find_counterparts`, then matches returned counterparts back
   to the source by AT-name or coordinates. This is the KN workflow from the
   2026-06-01 GRANDMA telecon (counterpart-of relations).
3. **Cone-search fallback** — match on RA/Dec when names disagree or are absent.

**Gap to close (Circex side):** there is no coordinate/cone tool today — all 7
tools are name-keyed. Add `search_by_position(ra, dec, radius_arcsec)` backed by
the `localization` field. This is the robust fallback and the only reliable join
for un-named optical transients. *Owned by Circex; small.*

**Gap to close (fritzbot side):** pass `tns_name` (normalized) as the query key,
and for KN programs thread the trigger `gw_event_id` from the program context.

---

## 2. Three integration surfaces

### A. Scripted enrichment — fritzbot Phase 1 → Circex worker (deterministic)
A new `fritzbot/core/circex_client.py` speaks Circex's TCP JSON-line protocol
(`{"tool","arguments","id"}` on `:8765`). During `fetch.enrich_source`, for each
source query `get_redshift` / `get_classification` / `search_gcn_circulars` by
`tns_name`, and attach a **`gcn` block** to the evidence record:

```jsonc
"gcn": {
  "matched_event": "AT2026NPZ",
  "match_basis": "tns_name|gw_counterpart|cone",
  "redshift": {"z": 0.071, "measure": "spectroscopic", "circular_id": 41234},
  "classification": {"class": "Ic-BL", "circular_id": 41250},
  "counterpart_of": "S260511x",
  "n_circulars": 3,
  "circular_ids": [41234, 41250, 41260]
}
```

- **Pros:** deterministic + cached in the daily snapshot, so ranking, the report,
  and the reproducibility guarantee all see it; survives offline replay.
- **Cons:** heaviest coupling — fritzbot needs a Circex worker reachable at run time.
- **Verdict:** worth it for the programs where GCN *is* the science (CNRS-KN/SN);
  optional elsewhere. Gate per-program via a `followup`/`enrich` config flag.

### B. Claude-reasoning enrichment — Phase 2 verdicts → Circex MCP (flexible)
Expose Circex's tools as an **MCP server connected to the fritzbot Claude
session** (finish the LeanMCP bridge stub). During verdict-writing, Claude calls
`get_redshift` / `get_classification` / `find_counterparts` / `search_gcn_circulars`
on demand — exactly how fritzbot already reaches the `skyportal` MCP tools.

- **Pros:** ~zero fritzbot code; Claude drills down only on the ambiguous cases
  (the REVIEW tier), which is where it pays off.
- **Cons:** non-deterministic; needs the MCP bridge finished; not in the snapshot.
- **Verdict:** the best *interactive* layer — use it for REVIEW-tier corroboration,
  not bulk enrichment.

### C. Decoupled via Fritz — Circex → Fritz annotations → fritzbot reads for free (loosest)
Circex already targets SkyPortal as a tool client. Have Circex **post its
extracted redshift/classification/counterpart as Fritz annotations/comments** on
the cross-matched source. fritzbot already ingests Fritz annotations in
`metrics`/`evidence` → it gets GCN data with **no new fritzbot coupling at all**,
and so does every other Fritz consumer.

- **Pros:** loosest coupling; neither process depends on the other being up;
  benefits the whole Fritz ecosystem; naturally idempotent (annotation origin).
- **Cons:** requires the name/cone cross-match to live in Circex + a Fritz write path.
- **Verdict:** the right **backbone** — the data flows through the substrate both
  tools already share.

---

## 3. Recommended architecture: **C as backbone + B for depth**

- **C** makes GCN-derived facts (z, class, counterpart) appear as Fritz
  annotations on matched sources. fritzbot consumes them today with zero new code;
  they show up in `evidence.ann` and feed ranking/verdicts like any annotation.
- **B** gives the Phase-2 Claude step on-demand drill-down for REVIEW-tier sources
  (read the actual circular text, chase a counterpart) via Circex MCP tools.
- **A** only if/when we want GCN enrichment *guaranteed in the reproducible
  snapshot* (e.g. for an auditable CNRS-KN report). Add it later behind a flag.

This keeps each tool independently runnable: Circex can backfill annotations on
its own cadence; fritzbot's daily run never blocks on a Circex worker.

---

## 4. Taxonomy alignment (do once, share)

- Circex classifies into **skyportal/timedomain-taxonomy** (175-class).
- fritzbot/LIONS Apply-to-Fritz uses **Fritz taxonomy 1018**, with `TYPE_MAP`
  already audited against its leaf classes (`II`→`II-norm`, `SLSN-I`→`Ic-SLSN`, …).
- Circex's taxonomy is the **superset**. Produce **one crosswalk**
  `timedomain-taxonomy → taxonomy-1018 leaf`, owned at the boundary (a shared
  YAML/JSON both tools read). Then a Circex classification can corroborate a
  fritzbot verdict *and* be Apply-to-Fritz-able with the correct leaf.

---

## 5. Corroboration semantics (reuse the LIONS pattern)

LIONS already has the template: SNID-fitted z vs known host z →
`z_consistency ∈ {consistent, marginal, inconsistent}` + a confidence bump.
Apply the identical idea to GCN:

- **GCN-z vs verdict/host-z** → consistent agreement bumps confidence; an
  inconsistent GCN z flags a likely wrong association.
- **GCN-class vs Claude class_guess** → agreement corroborates; disagreement
  routes to REVIEW (or downgrades confidence) rather than silently overriding.
- Surface a `gcn` line in the verdict notes (`[gcn: Ic-BL z=0.071 (circ 41250)] ✓`)
  exactly like the existing `[bot-snid: …]` line.

---

## 6. Reverse direction — fritzbot feeds Circex

The flow isn't one-way. fritzbot knows what's *live* tonight; Circex shouldn't
blindly extract all ~18k circulars:

- **Targeted backfill worklist:** fritzbot exports tonight's saved/scan event +
  TNS names → Circex prioritizes extracting *those* circulars first.
- **Trigger context:** fritzbot's CNRS-KN GW-trigger id tells Circex which
  `gw_event_id` to `find_counterparts` for, focusing extraction on the live campaign.

---

## 7. Phased plan

1. **Contract first** — agree the `gcn` evidence/annotation shape, the 3-tier join,
   and the taxonomy crosswalk. (doc + one YAML)
2. **Circex: add `search_by_position` (cone)** and a Fritz-annotation write path
   (surface C). Small, high-leverage.
3. **fritzbot: consume** — confirm GCN annotations flow through `metrics`/`evidence`;
   add the `[gcn: …]` corroboration line + z/class consistency (mirror LIONS).
4. **MCP bridge (surface B)** — finish the LeanMCP stub; connect Circex tools to the
   fritzbot Claude session for REVIEW-tier drill-down.
5. **Optional surface A** — `circex_client.py` for deterministic snapshot enrichment,
   behind a per-program flag, when an auditable CNRS-KN report needs it.
6. **Reverse worklist** — fritzbot exports tonight's events as a Circex backfill seed.

## Open questions for Michael
- Do CNRS-KN/SN events reliably carry an **AT/TNS name** in Circex's `event_name`,
  or is the AT name usually only in the body/counterpart? (decides whether tier-1
  name-join is enough or cone-search is mandatory from day one)
- Should GCN-derived classifications be allowed to **auto-Apply to Fritz**, or only
  ever *corroborate* a human/Claude verdict? (trust/triggering policy — currently
  everything in fritzbot is informative-only)
- Where should the **taxonomy crosswalk** live — in Circex (closer to the 175-class
  source) or in a shared repo both vendor?
