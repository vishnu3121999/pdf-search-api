-- Extensions
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS vector;

-- Documents
CREATE TABLE IF NOT EXISTS documents (
  doc_id     TEXT PRIMARY KEY,
  title      TEXT,
  version    TEXT,
  num_pages  INT,
  metadata   JSONB,
  created_at TIMESTAMPTZ DEFAULT now()
);

-- Segments
CREATE TABLE IF NOT EXISTS segments (
  segment_id TEXT PRIMARY KEY,
  doc_id     TEXT REFERENCES documents(doc_id) ON DELETE CASCADE,
  page_no    INT NOT NULL,
  type       TEXT NOT NULL CHECK (type IN ('paragraph','table','image')),
  text       TEXT,
  bbox       JSONB,
  metadata   JSONB,
  embedding  VECTOR(384),
  deleted    BOOLEAN DEFAULT FALSE,
  created_at TIMESTAMPTZ DEFAULT now(),
  updated_at TIMESTAMPTZ DEFAULT now()
);

-- Touch updated_at trigger
CREATE OR REPLACE FUNCTION touch_updated_at()
RETURNS TRIGGER AS $F$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END;
$F$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_touch_updated_at ON segments;
CREATE TRIGGER trg_touch_updated_at
BEFORE UPDATE ON segments
FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- Indexes
CREATE INDEX IF NOT EXISTS seg_text_trgm
  ON segments USING GIN (text gin_trgm_ops)
  WHERE deleted = FALSE;

CREATE INDEX IF NOT EXISTS seg_emb_hnsw
  ON segments USING hnsw (embedding vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);



CREATE INDEX IF NOT EXISTS seg_doc_page_type
  ON segments (doc_id, page_no, type)
  WHERE deleted = FALSE;

CREATE INDEX IF NOT EXISTS seg_doc_deleted
  ON segments (doc_id)
  WHERE deleted = FALSE;

-- ACL (optional)
CREATE TABLE IF NOT EXISTS documents_acl (
  doc_id    TEXT REFERENCES documents(doc_id) ON DELETE CASCADE,
  principal TEXT NOT NULL,
  role      TEXT NOT NULL CHECK (role IN ('viewer','editor','owner')),
  PRIMARY KEY (doc_id, principal)
);
