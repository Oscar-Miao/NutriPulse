ALTER TABLE meals ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;

CREATE TABLE water_day_versions (
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    local_date TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, local_date)
);
INSERT INTO water_day_versions(user_id, local_date)
SELECT user_id, local_date FROM water_logs GROUP BY user_id, local_date;

CREATE TRIGGER water_version_insert AFTER INSERT ON water_logs
BEGIN
    INSERT INTO water_day_versions(user_id, local_date) VALUES (NEW.user_id, NEW.local_date)
    ON CONFLICT(user_id, local_date) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER water_version_update AFTER UPDATE OF amount_ml ON water_logs
WHEN NEW.amount_ml != OLD.amount_ml
BEGIN
    INSERT INTO water_day_versions(user_id, local_date) VALUES (NEW.user_id, NEW.local_date)
    ON CONFLICT(user_id, local_date) DO UPDATE SET revision=revision+1;
END;
CREATE TRIGGER water_version_delete AFTER DELETE ON water_logs
BEGIN
    INSERT INTO water_day_versions(user_id, local_date) VALUES (OLD.user_id, OLD.local_date)
    ON CONFLICT(user_id, local_date) DO UPDATE SET revision=revision+1;
END;
