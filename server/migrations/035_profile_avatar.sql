CREATE TABLE profile_avatars (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  image_base64 TEXT,
  image_sha256 TEXT,
  mime_type TEXT,
  width INTEGER,
  height INTEGER,
  revision INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT,
  CHECK ((image_base64 IS NULL AND image_sha256 IS NULL AND mime_type IS NULL AND width IS NULL AND height IS NULL)
      OR (image_base64 IS NOT NULL AND image_sha256 IS NOT NULL AND mime_type IS NOT NULL AND width IS NOT NULL AND height IS NOT NULL
          AND length(image_base64)<=800000 AND length(image_sha256)=64
          AND mime_type='image/jpeg' AND width BETWEEN 1 AND 512 AND height BETWEEN 1 AND 512))
);
INSERT INTO profile_avatars(user_id) SELECT id FROM users;
CREATE TRIGGER profile_avatar_user_ai AFTER INSERT ON users BEGIN
  INSERT INTO profile_avatars(user_id) VALUES (NEW.id);
END;
CREATE TABLE avatar_update_requests (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  request_key TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  applied_revision INTEGER NOT NULL,
  completed_at TEXT NOT NULL,
  PRIMARY KEY(user_id,request_key)
);
