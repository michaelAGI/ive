-- Terms declarations share no key with activity. No per-request rows or IDs.
CREATE TABLE IF NOT EXISTS terms_daily (
    day TEXT PRIMARY KEY,
    total INTEGER NOT NULL CHECK (total > 0)
) WITHOUT ROWID;

-- Only aggregate rows are needed for reporting. Receipts make retries safe.
-- A separate one-use receipt records the first accepted day. It has no
-- shared key with any period and is never sent again after acknowledgement.
CREATE TABLE IF NOT EXISTS activity_first (
    digest TEXT PRIMARY KEY,
    first_day TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS activity_counts (
    period TEXT NOT NULL CHECK (period IN ('day', 'week', 'month')),
    starts_on TEXT NOT NULL,
    total INTEGER NOT NULL,
    PRIMARY KEY (period, starts_on)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS activity_receipts (
    period TEXT NOT NULL CHECK (period IN ('day', 'week', 'month')),
    starts_on TEXT NOT NULL,
    digest TEXT NOT NULL,
    PRIMARY KEY (period, starts_on, digest)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS activity_increment
AFTER INSERT ON activity_receipts
BEGIN
    INSERT INTO activity_counts (period, starts_on, total)
    VALUES (NEW.period, NEW.starts_on, 1)
    ON CONFLICT (period, starts_on) DO UPDATE SET total = total + 1;
END;
