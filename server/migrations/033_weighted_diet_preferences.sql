ALTER TABLE recipes ADD COLUMN cuisine_code TEXT;
ALTER TABLE recipes ADD COLUMN spice_level TEXT;
ALTER TABLE recipes ADD COLUMN preference_metadata_source TEXT;

CREATE TABLE dining_preferences_next (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  max_cost_cny REAL CHECK(max_cost_cny IS NULL OR max_cost_cny BETWEEN 1 AND 1000),
  max_cook_minutes INTEGER CHECK(max_cook_minutes IS NULL OR max_cook_minutes BETWEEN 5 AND 240),
  flavor_codes_json TEXT NOT NULL DEFAULT '[]',
  flavor_weights_json TEXT NOT NULL DEFAULT '{}',
  preferred_scenario TEXT NOT NULL DEFAULT 'self_cook'
    CHECK(preferred_scenario IN ('self_cook','takeout','dine_in','convenience','any')),
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT INTO dining_preferences_next(user_id,max_cost_cny,max_cook_minutes,flavor_codes_json,
    flavor_weights_json,preferred_scenario,updated_at)
SELECT user_id,max_cost_cny,max_cook_minutes,flavor_codes_json,
    (SELECT json_group_object(value,1.0) FROM json_each(flavor_codes_json)),
    preferred_scenario,updated_at FROM dining_preferences;
DROP TABLE dining_preferences;
ALTER TABLE dining_preferences_next RENAME TO dining_preferences;
