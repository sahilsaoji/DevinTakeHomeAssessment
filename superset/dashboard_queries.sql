-- ============================================================
-- Devin Remediation — Leadership Dashboard SQL
-- Database: remediation (the controller's Postgres DB)
-- Organized by the four executive questions.
--
-- ASSUMPTIONS (labeled and auditable):
--   2h   = engineering-hours saved per autonomous PR (manual-fix baseline)
--   $150 = blended senior-engineer hourly rate
--   $2   = approximate cost per Devin ACU
-- ============================================================


-- ════════════════════════════════════════════════════════════
-- HEADLINE KPI STRIP — "What do I read in five seconds?"
-- ════════════════════════════════════════════════════════════

-- Feeds: PRs Opened · Success Rate · Est Hours Saved · ACUs/PR
-- NOTE: filters pr_url IS NOT NULL (not status='pr_open') because the
-- orchestrator transitions pr_open → succeeded; pr_url is the authoritative
-- signal that a real PR was created.
SELECT
  COUNT(*) FILTER (WHERE pr_url IS NOT NULL)                                AS prs_opened,
  COUNT(*)                                                                   AS total_runs,
  ROUND(
    100.0 * COUNT(*) FILTER (WHERE pr_url IS NOT NULL)
    / NULLIF(COUNT(*), 0), 1
  )                                                                          AS success_rate_pct,
  COALESCE(SUM(acus_consumed), 0)                                            AS total_acus,
  ROUND(
    COALESCE(SUM(acus_consumed), 0)
    / NULLIF(COUNT(*) FILTER (WHERE pr_url IS NOT NULL), 0), 2
  )                                                                          AS acus_per_pr,
  -- ASSUMPTION: 2 engineering-hours saved per autonomous PR
  COUNT(*) FILTER (WHERE pr_url IS NOT NULL) * 2.0                          AS est_hours_saved
FROM issue_runs;


-- Median time-to-PR (minutes) — feeds the Median Time to PR KPI tile.
SELECT COALESCE(
  ROUND(
    percentile_cont(0.5) WITHIN GROUP (ORDER BY
      EXTRACT(EPOCH FROM (e2.ts - e1.ts)) / 60.0
    )::NUMERIC, 1
  ), 0
) AS median_minutes
FROM issue_runs r
JOIN status_events e1 ON e1.run_id = r.id AND e1.status = 'session_created'
JOIN status_events e2 ON e2.run_id = r.id AND e2.status = 'pr_open';


-- ════════════════════════════════════════════════════════════
-- SECTION 1 — VALUE DELIVERED
-- "What did this actually accomplish?"
-- ════════════════════════════════════════════════════════════

-- Cumulative PRs opened over time (area chart).
SELECT
  date_trunc('hour', updated_at)                                        AS hr,
  COUNT(*)                                                               AS prs_this_hour,
  SUM(COUNT(*)) OVER (ORDER BY date_trunc('hour', updated_at))          AS cumulative_prs
FROM issue_runs
WHERE pr_url IS NOT NULL
GROUP BY 1
ORDER BY 1;


-- Remediations table (trust anchor — leaders click through to the real PR).
SELECT
  issue_number,
  issue_title,
  status,
  session_url,
  pr_url,
  ROUND(acus_consumed::NUMERIC, 3) AS acus_consumed,
  updated_at
FROM issue_runs
ORDER BY updated_at DESC;


-- ════════════════════════════════════════════════════════════
-- SECTION 2 — RELIABILITY
-- "Can I trust it to run unattended?"
-- ════════════════════════════════════════════════════════════

-- Status funnel — full distribution across all states (bar chart).
SELECT status, COUNT(*) AS n
FROM issue_runs
GROUP BY status
ORDER BY n DESC;


-- Failure breakdown — only the terminal failures, so leadership sees
-- how it fails, not just that it does.
SELECT status, COUNT(*) AS n
FROM issue_runs
WHERE status IN ('failed', 'timed_out')
GROUP BY status
ORDER BY n DESC;


-- ════════════════════════════════════════════════════════════
-- SECTION 3 — VELOCITY
-- "Is it faster than humans doing this?"
-- ════════════════════════════════════════════════════════════

-- Throughput — runs created per hour (line chart).
SELECT date_trunc('hour', created_at) AS hr, COUNT(*) AS runs
FROM issue_runs
GROUP BY 1
ORDER BY 1;


-- Individual time-to-PR per run (IC drill-down table).
-- Measures session_created → pr_open gap from status_events.
SELECT
  r.issue_number,
  r.issue_title,
  ROUND(EXTRACT(EPOCH FROM (e2.ts - e1.ts)) / 60.0, 1) AS minutes_to_pr
FROM issue_runs r
JOIN status_events e1 ON e1.run_id = r.id AND e1.status = 'session_created'
JOIN status_events e2 ON e2.run_id = r.id AND e2.status = 'pr_open'
ORDER BY minutes_to_pr;


-- ════════════════════════════════════════════════════════════
-- SECTION 4 — COST / ROI
-- "What does it cost vs. what does it save?"
-- ════════════════════════════════════════════════════════════

-- ACUs consumed over time (area chart).
SELECT
  date_trunc('hour', updated_at)            AS hr,
  ROUND(SUM(acus_consumed)::NUMERIC, 3)     AS acus
FROM issue_runs
WHERE acus_consumed IS NOT NULL
GROUP BY 1
ORDER BY 1;


-- ROI summary — one row, all assumptions labeled.
-- Edit the multipliers here to adjust any assumption.
WITH base AS (
  SELECT
    COUNT(*) FILTER (WHERE pr_url IS NOT NULL)  AS prs,
    COALESCE(SUM(acus_consumed), 0)             AS total_acus
  FROM issue_runs
)
SELECT
  prs                                                                    AS prs_opened,
  prs * 2.0                                                              AS est_hours_saved,
  -- ASSUMPTION: $150/hr blended senior-engineer rate
  prs * 2.0 * 150.0                                                      AS est_cost_saved_usd,
  total_acus,
  -- ASSUMPTION: ~$2/ACU (approximate Devin compute pricing)
  total_acus * 2.0                                                       AS est_acu_cost_usd,
  ROUND(
    (prs * 2.0 * 150.0) / NULLIF(total_acus * 2.0, 0), 1
  )                                                                      AS roi_multiple
FROM base;
