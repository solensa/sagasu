CREATE TABLE IF NOT EXISTS reports (
  date TEXT PRIMARY KEY,
  payload TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new',      -- new | reported | shortlisted | dismissed | sold
  changed_by_phone INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS searches (
  kind TEXT NOT NULL,                       -- products | areas
  name TEXT NOT NULL,
  data TEXT NOT NULL DEFAULT '{}',
  removed INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (kind, name)
);
-- Used for photos only when R2 isn't enabled on the Cloudflare account
CREATE TABLE IF NOT EXISTS photos (
  key TEXT PRIMARY KEY,
  data BLOB NOT NULL,
  listing TEXT,
  uploaded TEXT NOT NULL
);
