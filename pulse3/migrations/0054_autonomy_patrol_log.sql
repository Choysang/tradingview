-- 0054_autonomy_patrol_log.sql
-- Closed-loop periodic patrol, self-healing audit log, and regime-adaptive self-evolution snapshots.

CREATE TABLE IF NOT EXISTS ops.patrol_run (
    patrol_id              uuid PRIMARY KEY,
    checked_at             timestamptz NOT NULL DEFAULT now(),
    overall_status         text NOT NULL CHECK (overall_status IN ('healthy', 'attention', 'degraded')),
    market_regime_code     text NOT NULL,
    checks_json            jsonb NOT NULL,
    actions_taken_json     jsonb NOT NULL DEFAULT '[]'::jsonb,
    evolution_summary_json jsonb NOT NULL DEFAULT '{}'::jsonb,
    recommendations_json   jsonb NOT NULL DEFAULT '[]'::jsonb
);

CREATE INDEX IF NOT EXISTS ops_patrol_run_checked_idx
    ON ops.patrol_run (checked_at DESC);

GRANT SELECT ON ops.patrol_run TO pulse_api, pulse_worker, pulse_coordinator;
GRANT INSERT, UPDATE ON ops.patrol_run TO pulse_worker, pulse_coordinator;
