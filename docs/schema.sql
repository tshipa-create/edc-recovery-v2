-- ============================================================
-- EDC Recovery v2 — Service-owned Snowflake tables
-- Database: PLANET42_LIVE_DB  |  Schema: RECOVERIES
-- Run once to initialise; safe to re-run (IF NOT EXISTS).
-- ============================================================

-- ────────────────────────────────────────────────────────────
-- TERMINATION_QUEUE
--
-- DWH writes here daily (replaces direct TERMINATION_LIST view
-- query). The service reads and marks PICKED_UP = TRUE.
-- ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS PLANET42_LIVE_DB.RECOVERIES.TERMINATION_QUEUE (
    CONTRACT_NUMBER  VARCHAR(50)    NOT NULL,
    SOURCE           VARCHAR(30)    DEFAULT 'DAILY_VIEW',
    -- SOURCE values: DAILY_VIEW | EARLY_TERMINATION | MANUAL
    QUEUED_AT        TIMESTAMP_NTZ  DEFAULT CURRENT_TIMESTAMP(),
    PICKED_UP        BOOLEAN        DEFAULT FALSE,
    PICKED_UP_AT     TIMESTAMP_NTZ,
    CONSTRAINT pk_termination_queue PRIMARY KEY (CONTRACT_NUMBER)
);

-- ────────────────────────────────────────────────────────────
-- TERMINATION_ACCOUNTS
--
-- One row per contract. The service owns this table entirely.
-- ────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS (
    CONTRACT_NUMBER       VARCHAR(50)    NOT NULL,

    -- State machine
    STATE                 VARCHAR(30)    NOT NULL DEFAULT 'CANDIDATE',
    -- CANDIDATE | NOTIFICATION_SENT | OUTSOURCED | VEHICLE_SECURED
    -- | REINSTATED | ABSCONDED | ON_HOLD | CANCELLED | COMPLETED
    HOLD_REASON           VARCHAR(100),

    -- Origin
    SOURCE                VARCHAR(30)    DEFAULT 'DAILY_VIEW',
    DPD                   INTEGER,
    OUTSTANDING_BALANCE   FLOAT,

    -- External IDs
    SWORDFISH_ACCOUNT_ID  INTEGER,
    MOBALYZ_DEAL_NUMBER   VARCHAR(100),

    -- Timestamps
    QUEUED_AT             TIMESTAMP_NTZ,
    NOTIFICATION_SENT_AT  TIMESTAMP_NTZ,
    OUTSOURCED_AT         TIMESTAMP_NTZ,
    SECURED_AT            TIMESTAMP_NTZ,
    UPDATED_AT            TIMESTAMP_NTZ  DEFAULT CURRENT_TIMESTAMP(),

    -- In Bond
    IN_BOND_S3_KEY        VARCHAR(500),

    CONSTRAINT pk_termination_accounts PRIMARY KEY (CONTRACT_NUMBER)
);

-- Useful indexes
CREATE INDEX IF NOT EXISTS idx_ta_state      ON PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS (STATE);
CREATE INDEX IF NOT EXISTS idx_ta_updated    ON PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS (UPDATED_AT);
CREATE INDEX IF NOT EXISTS idx_ta_notified   ON PLANET42_LIVE_DB.RECOVERIES.TERMINATION_ACCOUNTS (NOTIFICATION_SENT_AT);
