-- The former default meant "avoid", not a reported clinical severity.
-- Do not infer a degree from that historical flag.
CREATE TABLE user_allergies_next (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  allergen_code TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'unknown',
  notes TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(user_id, allergen_code)
);
INSERT INTO user_allergies_next(id,user_id,allergen_code,severity,notes,active)
  SELECT id,user_id,allergen_code,CASE severity WHEN 'avoid' THEN 'unknown' ELSE severity END,notes,active
  FROM user_allergies;
DROP TABLE user_allergies;
ALTER TABLE user_allergies_next RENAME TO user_allergies;
