CREATE TABLE IF NOT EXISTS telemetry_readings (
    id BIGSERIAL PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    level_pct DOUBLE PRECISION,
    distance_mm DOUBLE PRECISION,
    water_depth_cm DOUBLE PRECISION,
    motor_amps DOUBLE PRECISION,
    pipe_raw INTEGER,
    alarm_mode SMALLINT NOT NULL DEFAULT 0,
    uptime_s INTEGER NOT NULL DEFAULT 0,
    dry_timer_s DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    warn_pct DOUBLE PRECISION,
    stop_pct DOUBLE PRECISION,
    restart_pct DOUBLE PRECISION,
    sensor_ok BOOLEAN NOT NULL DEFAULT TRUE,
    motor_on BOOLEAN NOT NULL DEFAULT FALSE,
    motor_running BOOLEAN,
    buzzer_on BOOLEAN,
    water_in_pipe BOOLEAN,
    fault BOOLEAN NOT NULL DEFAULT FALSE,
    fault_latched BOOLEAN NOT NULL DEFAULT FALSE,
    dry_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    warn_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    full_alarm BOOLEAN NOT NULL DEFAULT FALSE,
    tank_hold BOOLEAN NOT NULL DEFAULT FALSE,
    fault_code VARCHAR(32) NOT NULL DEFAULT 'NONE',
    motor_state VARCHAR(32) NOT NULL DEFAULT 'STOPPED',
    fault_detail VARCHAR(160) NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_telemetry_recorded_at
    ON telemetry_readings (recorded_at DESC);
