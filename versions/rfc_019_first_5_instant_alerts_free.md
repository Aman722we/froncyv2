# RFC-019 (Amended & Locked): First 5 Instant Alerts Free (`B-008`)

> **Status:** Amended per Claude Peer Review (Persona 2) — Ready for `"proceed"` to start Persona 3.  
> **Depends On:** RFC-018 (`UNIFIED_JOB_FILTER=true`) live in production before enabling for Free users.  
> **Cost Impact:** \$0 extra LLM spend (reuses existing crawl/matching loop).

---

## 1. Premise & Verified Baseline

* **What this adds:** Adds a free preview tier of up to **5 instant alerts** so Free users can experience real-time job alerts before paying. *(Does NOT replace a 7-day trial — `ENABLE_FREE_TRIAL` stays `False`.)*
* **Experiment status:** At **`16` Free / `1` Pro** on `bot_id=1` (`31` Free / `1` Pro on `bot_id=2`), we cannot run a statistically valid 3-vs-5 A/B test. We ship **`N = 5`** as a single time-boxed experiment with a fixed review date.
* **Verified DB Primary Key:** `users` PK is **`users_bot_telegram_pkey (telegram_id, bot_id)`** — multi-tenant scoping by `(telegram_id, bot_id)` is safe. `telegram_id = 5187310177` exists on both `bot_id=1` and `bot_id=2`.
* **Fixed Review Date & Decision Rule:**
  * **Baseline block rate (`bot_id=1`, onboarded Free users, measured 2026-12-27):** **`6 / 22 = 27.3%`** (`16` unblocked active Free, `6` blocked).
  * **Duplicate audit (`instant_alerts_sent`, measured 2026-12-27):** `1,803` total rows, **`541` duplicate `(telegram_id, job_id)` groups** (`541` excess rows — from multi-tenant `5187310177` across `bot_id=1` and `bot_id=2`). Backup + dedupe required before adding `UNIQUE (telegram_id, bot_id, job_id)`.
  * **Review Date:** **`2027-01-17`** (21 days from launch).
  * **Decision Rule:** *At 21 days (`2027-01-17`), if **0 Free users** have tapped Unlock/Upgrade from Alert 5/5 or Alert #6 teaser, turn `FREE_INSTANT_ALERTS_ENABLED=false`. With ~16 unblocked Free users, a **single new block** triggers a log review (not an automatic shutdown); `>= 3` new blocks attributable within 48h of a free alert triggers pause & review.*

---

## 2. Additive DB Migration (Own Release, Step 1)

```sql
ALTER TABLE users
  ADD COLUMN IF NOT EXISTS free_instant_alerts_used INT NOT NULL DEFAULT 0,
  ADD COLUMN IF NOT EXISTS free_instant_alerts_paywall_shown BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE instant_alerts_sent
  ADD COLUMN IF NOT EXISTS bot_id INT NOT NULL DEFAULT 1;

-- Dedupe existing rows (if any) before creating unique index on (telegram_id, bot_id, job_id)
CREATE UNIQUE INDEX IF NOT EXISTS uq_instant_alerts_user_bot_job
  ON instant_alerts_sent (telegram_id, bot_id, job_id);
```

---

## 3. Feature Flags & Config (`config.py`)

* `FREE_INSTANT_ALERTS_ENABLED: bool = False`
* `FREE_INSTANT_ALERTS_LIMIT: int = 5`
* `FREE_INSTANT_ALERTS_MIN_SCORE: int = 65`
* `FREE_INSTANT_ALERTS_MIN_GAP_HOURS: int = 4` *(prevents bursting across overlapping crawls)*
* `FREE_INSTANT_ALERTS_MAX_PER_CRAWL: int = 1`
* `FREE_INSTANT_ALERTS_BOT_IDS: str = "1"` *(parsed once & validated; invalid/empty -> empty set, safe off)*
* `FREE_INSTANT_ALERTS_TEST_USERS: str = ""` *(comma-separated `telegram_id` allowlist for Step 2 QA before enabling for all 16 users on `bot_id=1`)*

**Fail-closed guard:** If `not settings.UNIFIED_JOB_FILTER`, skip Free preview entirely and log **once per cycle** (`[FreePreview] disabled=unified_filter_off`), NOT once per user.

---

## 4. Exact Claim, Send & Safe Rollback Semantics (One Helper)

All counter logic lives inside a single cohesive helper module/set of functions:

1. **Eligibility & Pacing Check (per `(telegram_id, bot_id)`):**
   * `plan == 'free'`, `is_onboarded = TRUE`, not deleted/blocked/paused, `notify_instant_alerts != FALSE`, `bot_id` in parsed `FREE_INSTANT_ALERTS_BOT_IDS` (and if `TEST_USERS` non-empty, `telegram_id` in allowlist).
   * At least **`4 hours`** since last row in `instant_alerts_sent` for `(telegram_id, bot_id)`.
   * Job passes **`UNIFIED_JOB_FILTER` `ALLOW`** (never `REVIEW`/`DROP`, never unverified `REMOTE_AMBIGUOUS`, never unfollowed aggregator), `score >= 65`, `missing_title_tech == []`, `min_yoe - u_exp <= 1`, NOT in `jobs_sent_log` or `instant_alerts_sent`.
2. **Atomic Claim + Dedupe (ONE DB Transaction):**
   * `UPDATE users SET free_instant_alerts_used = free_instant_alerts_used + 1 WHERE telegram_id = $1 AND bot_id = $2 AND free_instant_alerts_used < $3 RETURNING free_instant_alerts_used`
   * `INSERT INTO instant_alerts_sent (telegram_id, bot_id, job_id) VALUES ($1, $2, $4)` (unique constraint guarantees no duplicate claim for the same job!).
   * Use the **`RETURNING` slot value** directly for the `X/5` header — never a separate `SELECT`.
3. **Send with Silent Night Mode (`10 PM – 8 AM IST`):**
   * Route via `safe_send_message(..., disable_notification=is_night_window and silent_night_mode, bot_id=bot_id)`.
   * **Return classification (strict!):**
     * **Success:** keep claimed credit, write `jobs_sent_log`.
     * **Definite failure (`Forbidden`, `BadRequest`, explicit non-delivery):** **roll back** credit (`GREATEST(0, free_instant_alerts_used - 1)`) AND delete the pending `instant_alerts_sent` row.
     * **Ambiguous failure / timeout (`TimedOut`, `NetworkError`, unknown):** **DO NOT roll back** credit (Telegram may have delivered it!), and **write `jobs_sent_log`** anyway so the job is never resent.
4. **Plan Transitions (Never Reset Counter or Teaser Flag):**
   * **Upgrade to Pro:** counter persists (Pro ignores it).
   * **Cancel back to Free:** counter persists (no subscribe/cancel reset loop).
   * **`/masstrial`:** trial skips Free preview; when trial expires back to Free, counter persists intact.
   * `free_instant_alerts_paywall_shown` NEVER resets on plan change.
5. **RFC-003 Weekly Sample Interaction:**
   * Skip weekly sample while `free_instant_alerts_used < limit`.
   * **Resume** normal weekly sample after credits are exhausted (separate from one-time Alert #6 teaser).

---

## 5. Exact Copy & Trust Rules (Alerts 1–5 + Alert #6 Teaser)

* **NO `"Sent before LinkedIn"`**, NO urgency language, NO hardcoded `₹99`, NO `"1 tap"`.
* **Freshness:** Use RFC-012 `format_job_freshness()` strictly (never say `"Posted X mins ago"` for date-only sources).
* **Alerts 1/5 – 4/5:**
  * Header: `⚡ FREE INSTANT ALERT (X/5)`
  * Buttons: `[ 🔗 Apply Now ]` first, `[ ⚙️ Manage Alerts ]`, then Follow/Mute. *(NO `"Unlock Unlimited"` button on alerts 1–4 so they don't feel salesy!)*
  * Footer when other matches were deferred in the same crawl: `More matches will be in your 9 AM digest.`
* **Alert 5/5:** Same card + factual line (`"5 of 5 free instant alerts used."`) + `[ ⚡ Unlock Instant Alerts (₹<live_price>/mo) ]`.
* **Alert #6 Teaser (ONCE EVER when `used >= 5` and `paywall_shown = FALSE`):**
  * **Shows the real company, role title, location, match %, and honest freshness** (no hiding public data!).
  * States plainly that the 5 free instant alerts are used and this role is shared directly (not withheld from the normal 9 AM digest).
  * Shows live dynamic price from `pricing_service` + `Renews monthly · Cancel anytime in Settings`.
  * Buttons: `[ 🔗 Apply Now ]`, `[ ⚡ Unlock Instant Alerts (₹<live_price>/mo) ]`, `[ ⚙️ Manage Alerts ]`.
  * Respects pause, block, and silent night delivery.
* **Starvation transparency (Settings / status text):**
  * Show `"Free instant alerts: X/5 used. We only send strong matches (65%+), so this can take days."`

---

## 6. Privacy-Safe Telemetry (`[FreePreview]` — NO Job Titles / Profile Data!)

Log structured events scoped by `uid` + `bot_id`:
* `free_alert_sent (slot, score)`
* `free_alert_rollback_definite` / `free_alert_timeout_kept`
* `teaser_sent`
* `apply_click`, `unlock_tap`, `upgrade_tap`, `checkout_opened`, `payment_completed`
* `block_or_mute` (within 48h of free alert)
* Daily gate-by-gate starvation counts (`eligible_users`, `passed_filter`, `passed_score`, `passed_yoe`, `zero_of_five_7d`)

---

## 7. Required Tests & Rollout Order

**Required Tests:**
* Concurrent claims never exceed limit per `(telegram_id, bot_id)`.
* Definite send failure restores credit; ambiguous timeout does NOT restore credit and writes `jobs_sent_log` so job isn't resent.
* User on two bots (`5187310177`) has completely independent counters.
* Upgrade, cancel, and trial-end transitions preserve both counter and teaser flag.
* Teaser fires once, shows real company/role, respects pause/block & night mode.
* Fail-closed when `UNIFIED_JOB_FILTER=False` (logs once, not per user).
* Malformed/empty `FREE_INSTANT_ALERTS_BOT_IDS` fails safely to empty set.
* Salesforce-profile fixture passes RFC-018 + RFC-019 gates.
* Starvation user gets no alert and no error.
* Flag off reproduces current behavior cleanly.

**Rollout Order:**
1. Migration (columns, `bot_id` backfill, unique index) in its own step.
2. Atomic claim + safe rollback behind flag, allowlisted to test account (`FREE_INSTANT_ALERTS_TEST_USERS`).
3. Log gate-by-gate starvation counts for a few days.
4. Enable for all `16` Free users on `bot_id=1`; review on **`2027-01-17`**.
