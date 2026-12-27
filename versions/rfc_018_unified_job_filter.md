# RFC-018: Unified Job Filtering, Role Purity & Geo-Eligibility Engine

> **Status:** Approved by Peer Review (Persona 2 — Claude) — Proceeding to Persona 3 (Local Implementation behind `UNIFIED_JOB_FILTER` flag, no remote push).  
> **Renumbered:** RFC-018 (resolves numbering clash with Side Panel RFC-017).  
> **Fixes:** `B-006` (non-tech roles in instant alerts) and `B-007` (foreign remote geo leaks).  
> **Cost Impact:** \$0 extra LLM spend / \$0 extra Railway compute (deterministic pure-Python regex + JSON rules, zero external API calls).

---

## 0. Housekeeping & Baseline Data (2026-12-27)

* **Stage 0 Check:** Deadline (`2026-12-25 18:18 IST`) passed. *Action item for founder:* check & record in `Froncy_Command_Sheet` who completed the sheet and the Stage 0 verdict before promoting to `main`.
* **Live Prod Snapshot (`2,898` active `manual_jobs`):**
  * `992` `Data / AI / ML`, `908` `Software Engineering`, `335` `Backend & API Development`, `283` `DevOps & Cloud`, `150` `QA & Automation`, `145` `Fullstack Development`, `61` `Frontend Development`, `24` `Mobile Development`.
  * **Ambiguous `"Remote"` (`393` rows):** `246` (63%) are from **Speechify** (`0` India roles), `11` **Anduril Industries** (`0` India), `11` **Clera** (`0` India), `11` **Prompt** (`0` India), `8` **Phantom Wallet** (`0` India), `6` **Wikimedia Foundation** (`0` India). Only 5 of the top 20 have active India roles (`Rubrik` 24, `ZoomInfo` 4, `Oscilar` 2, `ElevenLabs` 1, `Pear VC` 1).
  * **Aggregators (`115` active rows):** `Jobgether` (55), `Welo Global` (37), `Weekday` (15), `Turing AI Core` (8).
  * **User-Referenced Jobs:** `1` distinct `saved_jobs.job_id` and `8` distinct `applications.job_id`.
* **Performance Claims:** No unmeasured latency/accuracy numbers quoted; actual counts and timings are measured on the golden test set and dry-run backfill.

---

## 1. Architecture: Single Source of Truth (`utils/job_filter.py` + `utils/role_rules.json` v2.0.0)

* **Pure Python:** `utils/job_filter.py` MUST NOT import `db`, `telegram`, `config`, or `httpx` — importable standalone for fast unit testing.
* **Structured Output:** Every evaluation returns:
  * `FilterResult(decision, reason, rule_version)` where `decision` ∈ `{ALLOW, REVIEW, DROP}`.
  * `GeoResult(bucket, allowed_for_india, confidence, reason, rule_version)` where `bucket` ∈ `{india_tech, india_non_tech, apac_eligible, remote_global, remote_ambiguous, foreign, unclassified_pending, unclassified}`.
* **Consolidates all fragmented lists:**
  * `services/career_sync.py` (`is_relevant_tech_job`, `_NON_CODING_CREATIVE_RE`)
  * `utils/geo_classifier.py` (`TECH_KEYWORDS`, `JUNK_KEYWORDS`, `is_location_foreign`)
  * `utils/messages.py` (`NON_TECH` substring veto)
  * `services/sheets_sync.py` (`_FOREIGN_REMOTE_RE`)
  * `services/linkedin_post_generator.py` (`NON_TECH_EXCLUSIONS`, `is_valid_tech_job`)
  * `utils/role_rules.json` (upgraded to `v2.0.0` preserving all `v1.0.0` keys for backward compatibility)

---

## 2. Explicit Rule Precedence

1. **Geo Normalization & Hard Vetoes (First):**
   * Strip dots between single letters (`u.s.a.` → `usa`, `u.s.` → `us`, `u.k.` → `uk`, `d.c.` → `dc`), normalize Unicode dashes & whitespace.
   * Citizenship / clearance locks (`us citizen`, `u s citizen`, `security clearance`, `itar`, `secret clearance`, `ts/sci`) → **`DROP` (`geo_citizenship_lock`)**.
   * Split multi-location on `;`, `|`, `\n`, ` / `. Classify each part independently:
     * `"India"` exact token only (never matches `"Indiana"`).
     * Uppercase `IN` code ONLY matches when preceded by an Indian city (e.g. `Bengaluru, IN`) or `"India"` appears in the string; `Indianapolis, IN` is `foreign`.
     * Mask `"New Mexico"` before checking `"Mexico"`.
     * Treat `"Georgia"` as ambiguous unless paired with `"Tbilisi"` or a US city/code.
     * Expand foreign countries, regions, and US hubs (`finland`, `belgium`, `bulgaria`, `croatia`, `costa rica`, `denmark`, `philippines`, `european union`, `emea`, `americas`, `latam`, `ny`, `nyc`, `sf`, `bay area`, `dc`, `nc`, `utah`, `san jose`, `colorado`, etc.).
     * Any India part → `india` (`Remote - India / US` = KEEP).
     * Else APAC (without `ex-india`) → `apac_eligible` (low confidence; NOT a global short-circuit for foreign parts).
     * Else explicit global/worldwide/anywhere (without foreign locks) → `remote_global`.
     * Else ALL parts explicit foreign (e.g., `Remote (EMEA)`, `Remote U.S.`, ` -REMOTE, BULGARIA-`) → `foreign` (**`DROP`**).
     * Else Workday `"N Locations"` → `unclassified_pending`.
     * Else generic `"Remote"` / `"WFH"` → `remote_ambiguous`.

2. **Role-Head Separation & Precedence:**
   * Split title at first `,`, ` - `, ` – `, ` | `, or `(` → `role_head` + `team_suffix`.
   * **Rule A — Strong Software Head (`ALLOW`):** Exact software/engineering head (`software engineer`, `software development engineer`, `sde`, `sdet`, `backend`, `frontend`, `fullstack`/`full-stack`, `data engineer`, `ml engineer`, `ai engineer`, `devops`, `sre`, `site reliability`, `platform engineer`, `cloud engineer`, `security engineer`, `qa engineer`, `test engineer`, `mobile`/`android`/`ios`/`flutter`, `quantitative developer`, `applied scientist`, `salesforce developer`). **Beats suffix words AND beats department vetoes** (keeps `"SDE II, Account Compliance Tech"`, `"Quantitative Developer, Risk Technology"`, `"Senior Engineer - GTM Tech"`).
   * **Rule B — Hard Non-Tech Head / Compound Non-SW Engineer (`DROP`):** Hard non-tech head (`account manager`, `recruiter`, `hr`, `sales`, `marketing`, `scrum master`, `project manager`, `business analyst`, `graphic designer`, `motion designer`, `video editor`, `lyric translation`, `translation`, `reviewer`, `product trainer`, `product advisor`, `product manager`, `compliance analyst`, `executive - reporting`, `operations specialist`, `wellbeing`, `ai trainer`, `copywriter`, `procurement`, `logistics`, `facilities`). Also non-separator compound rule: non-SW domain word immediately before `engineer` (`logistics`, `mechanical`, `civil`, `structural`, `electrical`, `procurement`, `sales`, `value`, `operations` unless `devops`/`sre` present) → **`DROP`**.
   * **Rule C — Review Bucket (`REVIEW`):** `solutions engineer`, `forward deployed engineer`, `customer engineer`, `gtm engineer`, bare ambiguous tech terms (`data`, `ai`, `developer`, `engineer` without clear software head), or titles failing strong head while passing weak department check.
   * **Rule D — Weak Department Veto:** Applies ONLY when `role_head` did NOT match Rule A.

---

## 3. Carry-Over Decisions (Claude's 5 Conditions)

1. **Dynamic Verified-India Company Set (NO hardcoded company names!):**
   * A company is **India-verified** if it has `>= 1` active job classified as `india` (`india_tech`) in `manual_jobs` within the last **30 days**.
   * Computed once per crawl / cached per sync cycle (no hardcoded `"Rubrik, ZoomInfo, ..."` list).
   * Automatically adapts the week a company begins or stops hiring in India.
2. **Backfill Protection Decision (Explicit Policy):**
   * **Policy: SKIP deactivating any job referenced in `saved_jobs` OR `applications`.**
   * Keeps user history 100% consistent with zero broken references; writes full deactivated ID list to `scratch/rfc018_deactivated_ids.json` + one-line SQL undo script (`UPDATE manual_jobs SET is_active = TRUE WHERE id = ANY(...)`).
   * **Must be dry-run first** with 50 sampled rows per reason reviewed before executing any `UPDATE`.
3. **Stage 0 Note:** Tracked in Section 0 above (founder to log exact sheet count & verdict).
4. **Conservative Ingestion (`DROP` vs `REVIEW`):**
   * Only skip LLM metadata extraction on **high-confidence `DROP`** (`geo_foreign`, `geo_citizenship_lock`, `hard_non_tech_head`, `non_sw_compound_engineer`).
   * Put weaker/borderline cases into **`REVIEW`** — stored/flagged and logged with `reason` + `rule_version` so weekly reason counts can be audited before widening `DROP`.
5. **`REVIEW` Bucket Behavior Per Surface (Explicit Matrix):**

| Surface | `ALLOW` | `REVIEW` | `DROP` | `REMOTE_AMBIGUOUS` | Unfollowed Aggregator |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **Instant Alerts (Pro & Free Sample)** | ✅ Send | ❌ Exclude | ❌ Exclude | ✅ **Only if** company is dynamic India-verified *(30d)* | ❌ Exclude *(keep if followed)* |
| **Daily Morning Feed** | ✅ Show | ❌ Exclude *(for now)* | ❌ Exclude | ✅ Show *(labeled `Location unspecified`)* | ✅ Existing rule |
| **Browse Jobs (`/jobs`)** | ✅ Show | ✅ Show | ❌ Exclude | ✅ Show *(labeled `Location unspecified`)* | ✅ Existing rule |
| **`Live_Jobs` Sheet Sync** | ✅ Include | ❌ Exclude | ❌ Exclude | ❌ Exclude *(keep India/Global clean)* | ❌ Exclude |

---

## 4. Feature Flag & Safe Rollout

* Config flag: **`UNIFIED_JOB_FILTER: bool = False`** in `config.py` (matches `DIGEST_QUALITY_GATES` pattern).
  * When `False`: existing behavior stays untouched; optional shadow logging records `[FilterShadow]` disagreements.
  * When `True`: enforces RFC-018 precedence and surface matrix everywhere.
* **Separate Follow-up (before `B-008`):** Add `bot_id` column migration on `instant_alerts_sent`.
* **Never push to remote (`develop` / `main`) until dry-run backfill report is reviewed.**
