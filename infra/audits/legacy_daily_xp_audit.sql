-- Legacy decision-gate Daily: XP farming audit (READ-ONLY)
--
-- Context: POST /daily/attempt (retired to 410 in PR #74, deployed
-- 2026-12-25) trusted the client completely. It scored whatever
-- `decisions` list it was sent: is_correct, response times, and the number
-- of decisions were all client-supplied and never checked against the
-- scenario. It also accepted ANY daily_challenge_id, not just today's.
--
-- A legitimate attempt has at most 6 decisions (DAILY_GATE_LIMIT) and at
-- most 1250 points (6x100 + 6x50 speed + 150 clutch + 200 perfection).
-- XP was max(10, score/3) + 5 * current_streak, logged in xp_transactions
-- with source_type = 'daily' and source_id = daily_attempts.id.
--
-- Every statement here is a SELECT inside a READ ONLY transaction.
-- Nothing is changed. Decide on cleanup only after reading the output.
--
-- Result on production, 2026-12-25: one legacy attempt ever (2026-07-17,
-- the founder's own test, 96 XP), no red flags. Nothing was farmed.
--
-- Run it from PowerShell (one line; the container supplies the DB env):
--   Get-Content -Raw infra\audits\legacy_daily_xp_audit.sql | ssh -i "$HOME\.ssh\breachreplay-key.pem" ec2-user@32.195.1.149 'cd /home/ec2-user/breachreplay && docker compose -f docker-compose.prod.yml exec -T db sh -c ''psql -U $POSTGRES_USER -d $POSTGRES_DB -P pager=off'''

BEGIN TRANSACTION READ ONLY;

-- 1. Size of the problem: legacy attempts and the XP they paid out.
SELECT count(*)                                   AS legacy_attempts,
       count(DISTINCT a.user_id)                  AS players,
       min(a.completed_at)                        AS first_attempt,
       max(a.completed_at)                        AS last_attempt,
       coalesce(sum(x.amount), 0)                 AS xp_paid
FROM daily_attempts a
LEFT JOIN xp_transactions x
       ON x.source_type = 'daily' AND x.source_id = a.id;

-- 2. Each legacy attempt that breaks a rule the real game enforced.
--    A row here is evidence of a forged request, not a guess.
WITH att AS (
    SELECT a.*,
           c.challenge_date,
           c.challenge_number,
           x.amount AS xp_paid,
           (SELECT count(*) - count(DISTINCT d->>'gate_id')
              FROM jsonb_array_elements(coalesce(a.decision_log, '[]'::jsonb)) d)
               AS duplicate_gates,
           (SELECT count(*)
              FROM jsonb_array_elements(coalesce(a.decision_log, '[]'::jsonb)) d
             WHERE (d->>'is_correct')::boolean
               AND (d->>'chosen_index') IS DISTINCT FROM (d->>'correct_index'))
               AS correct_but_wrong_choice,
           (SELECT count(*)
              FROM jsonb_array_elements(coalesce(a.decision_log, '[]'::jsonb)) d
             WHERE (d->>'response_time_seconds')::float < 1.0)
               AS sub_second_answers
    FROM daily_attempts a
    JOIN daily_challenges c ON c.id = a.daily_challenge_id
    LEFT JOIN xp_transactions x
           ON x.source_type = 'daily' AND x.source_id = a.id
)
SELECT u.email,
       u.public_display_handle,
       att.challenge_number,
       att.challenge_date,
       att.completed_at,
       att.score,
       att.decisions_correct || '/' || att.decisions_total AS correct,
       att.time_taken_seconds,
       att.xp_paid,
       concat_ws(', ',
         CASE WHEN att.score > 1250 THEN 'score over max' END,
         CASE WHEN att.decisions_total > 6 THEN 'more than 6 decisions' END,
         CASE WHEN att.duplicate_gates > 0 THEN 'same gate answered twice' END,
         CASE WHEN att.correct_but_wrong_choice > 0 THEN 'marked correct but wrong choice' END,
         CASE WHEN att.completed_at::date <> att.challenge_date THEN 'played on a different day' END,
         CASE WHEN att.sub_second_answers >= 3 THEN 'three or more sub-second answers' END
       ) AS red_flags
FROM att
JOIN users u ON u.id = att.user_id
WHERE att.score > 1250
   OR att.decisions_total > 6
   OR att.duplicate_gates > 0
   OR att.correct_but_wrong_choice > 0
   OR att.completed_at::date <> att.challenge_date
   OR att.sub_second_answers >= 3
ORDER BY att.xp_paid DESC NULLS LAST, att.score DESC;

-- 3. Per player: how much of their XP came from flagged attempts, and
--    whether they hold a Daily achievement they could only have farmed.
--    'daily_perfect' needs score >= 1250; 'daily_3/7/30' need a streak.
WITH flagged AS (
    SELECT a.id, a.user_id
    FROM daily_attempts a
    JOIN daily_challenges c ON c.id = a.daily_challenge_id
    WHERE a.score > 1250
       OR a.decisions_total > 6
       OR a.completed_at::date <> c.challenge_date
       OR (SELECT count(*) - count(DISTINCT d->>'gate_id')
             FROM jsonb_array_elements(coalesce(a.decision_log, '[]'::jsonb)) d) > 0
       OR (SELECT count(*)
             FROM jsonb_array_elements(coalesce(a.decision_log, '[]'::jsonb)) d
            WHERE (d->>'is_correct')::boolean
              AND (d->>'chosen_index') IS DISTINCT FROM (d->>'correct_index')) > 0
)
SELECT u.email,
       u.public_display_handle,
       u.xp_total,
       u.career_tier,
       count(DISTINCT f.id)                                   AS flagged_attempts,
       coalesce(sum(x.amount), 0)                             AS flagged_xp,
       round(100.0 * coalesce(sum(x.amount), 0) / nullif(u.xp_total, 0), 1)
                                                              AS pct_of_total_xp,
       s.current_streak,
       s.longest_streak,
       (SELECT string_agg(k, ', ')
          FROM jsonb_array_elements_text(coalesce(u.achievements, '[]'::jsonb)) k
         WHERE k IN ('daily_3', 'daily_7', 'daily_30', 'daily_perfect'))
                                                              AS daily_achievements
FROM flagged f
JOIN users u ON u.id = f.user_id
LEFT JOIN xp_transactions x
       ON x.source_type = 'daily' AND x.source_id = f.id
LEFT JOIN user_streaks s ON s.user_id = u.id
GROUP BY u.id, u.email, u.public_display_handle, u.xp_total, u.career_tier,
         s.current_streak, s.longest_streak
ORDER BY flagged_xp DESC;

-- 4. The XP leaderboard as it stands, with each player's legacy-Daily
--    share. A high share is worth a look even without a red flag above,
--    because the route could be farmed within the visible limits too
--    (6 forged "correct" answers = 1250 pts = ~416 XP a day, plus streak).
SELECT u.email,
       u.public_display_handle,
       u.xp_total,
       coalesce(sum(x.amount) FILTER (WHERE x.source_type = 'daily'), 0)        AS legacy_daily_xp,
       coalesce(sum(x.amount) FILTER (WHERE x.source_type = 'action_run'), 0)   AS action_run_xp,
       coalesce(sum(x.amount) FILTER (WHERE x.source_type = 'achievement'), 0)  AS achievement_xp,
       round(100.0 * coalesce(sum(x.amount) FILTER (WHERE x.source_type = 'daily'), 0)
             / nullif(u.xp_total, 0), 1)                                        AS pct_legacy_daily
FROM users u
LEFT JOIN xp_transactions x ON x.user_id = u.id
WHERE u.xp_total > 0
GROUP BY u.id, u.email, u.public_display_handle, u.xp_total
ORDER BY u.xp_total DESC
LIMIT 50;

ROLLBACK;
