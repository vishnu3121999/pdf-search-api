#!/usr/bin/env python3
import argparse, json, os, sys, hashlib, math, time
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv
from tqdm import tqdm

# Optional ST
USE_ST = False
try:
    if os.environ.get("EMBEDDINGS_PROVIDER", "hash").lower() == "st":
        from sentence_transformers import SentenceTransformer
        USE_ST = True
except Exception:
    USE_ST = False

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://pdfuser:pdfpass@localhost:5432/pdfsearch")
EMBEDDINGS_PROVIDER = os.environ.get("EMBEDDINGS_PROVIDER", "hash").lower()
EMBED_DIM = 384

def hash_embed(text: str, dim: int = EMBED_DIM) -> List[float]:
    # Simple hashed bag-of-words into fixed dim; L2-normalize
    vec = [0.0] * dim
    for tok in text.lower().split():
        h = int(hashlib.sha1(tok.encode("utf-8")).hexdigest(), 16)
        idx = h % dim
        vec[idx] += 1.0
    # L2 norm
    s = math.sqrt(sum(v*v for v in vec)) or 1.0
    return [v / s for v in vec]

ST_MODEL = None
if USE_ST:
    print("Loading Sentence-Transformers model (all-MiniLM-L6-v2)...")
    ST_MODEL = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")

def embed_text(text: str) -> List[float]:
    if USE_ST and ST_MODEL is not None:
        vec = ST_MODEL.encode([text], normalize_embeddings=True)[0].tolist()
        # ensure length
        if len(vec) != EMBED_DIM:
            raise RuntimeError(f"Model returned dim {len(vec)}, expected {EMBED_DIM}")
        return vec
    return hash_embed(text, EMBED_DIM)

def to_pgvector_literal(vec: List[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

def chunk_text(text: str, max_tokens: int = 120, overlap: int = 20) -> List[str]:
    # Simple whitespace token chunking for demo
    toks = text.split()
    chunks = []
    i = 0
    while i < len(toks):
        chunk = toks[i:i+max_tokens]
        if not chunk:
            break
        chunks.append(" ".join(chunk))
        i += max_tokens - overlap if max_tokens > overlap else max_tokens
    return chunks or [text]

@dataclass
class Segment:
    segment_id: str
    doc_id: str
    page_no: int
    type: str
    text: str
    bbox: Optional[Dict[str, Any]]
    metadata: Dict[str, Any]
    embedding: List[float]
    deleted: bool = False

def stable_id(doc_id: str, page_no: int, typ: str, content: str) -> str:
    h = hashlib.sha256(f"{doc_id}|{page_no}|{typ}|{hashlib.sha1(content.encode()).hexdigest()}".encode()).hexdigest()
    return h

def build_segments(doc: Dict[str, Any]) -> Tuple[List[Segment], Dict[str, Any]]:
    doc_id = doc["doc_id"]
    title = doc.get("title")
    version = doc.get("version", "v1")
    num_pages = doc.get("num_pages", 0)
    meta = {k: v for k, v in doc.items() if k not in ("paragraphs","tables","images")}

    segments: List[Segment] = []

    # Paragraphs
    for p in doc.get("paragraphs", []):
        page_no = int(p["page_no"])
        bbox = p.get("bbox")
        for ch in chunk_text(p.get("text","")):
            seg_text = ch.strip()
            if not seg_text:
                continue
            seg_id = stable_id(doc_id, page_no, "paragraph", seg_text)
            emb = embed_text(seg_text)
            segments.append(Segment(seg_id, doc_id, page_no, "paragraph", seg_text, bbox, {"source":"paragraph"}, emb))

    # Tables
    for t in doc.get("tables", []):
        page_no = int(t["page_no"])
        bbox = t.get("bbox")
        headers = t.get("headers", [])
        rows = t.get("rows", [])
        caption = t.get("caption")
        # Represent as TSV lines
        head = "\t".join(headers) if headers else ""
        lines = ["\t".join(map(str, r)) for r in rows]
        table_text = (head + "\n" + "\n".join(lines)).strip()
        # chunk rows by N lines
        N = 10
        for i in range(0, len(lines) or 1, max(1, N)):
            part_lines = lines[i:i+N] if lines else []
            block_text = (head + "\n" + "\n".join(part_lines)).strip() if head or part_lines else "[empty table]"
            seg_text = (caption + "\n" + block_text).strip() if caption else block_text
            seg_id = stable_id(doc_id, page_no, "table", f"{i}|{seg_text}")
            emb = embed_text(seg_text)
            segments.append(Segment(seg_id, doc_id, page_no, "table", seg_text, bbox, {"source":"table","i":i,"headers":headers,"rows_count":len(rows)}, emb))

    # Images
    for im in doc.get("images", []):
        page_no = int(im["page_no"])
        bbox = im.get("bbox")
        caption = im.get("caption", "[image]")
        seg_text = caption
        seg_id = stable_id(doc_id, page_no, "image", seg_text)
        emb = embed_text(seg_text)
        segments.append(Segment(seg_id, doc_id, page_no, "image", seg_text, bbox, {"source":"image"}, emb))

    doc_meta = {
        "doc_id": doc_id,
        "title": title,
        "version": version,
        "num_pages": num_pages,
        "metadata": meta
    }
    return segments, doc_meta

def upsert(db: psycopg.Connection, doc_meta: Dict[str, Any], segments: List[Segment]) -> None:
    with db.cursor() as cur:
        # documents
        cur.execute(
            """
            INSERT INTO documents(doc_id, title, version, num_pages, metadata)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (doc_id) DO UPDATE SET
              title = EXCLUDED.title,
              version = EXCLUDED.version,
              num_pages = EXCLUDED.num_pages,
              metadata = EXCLUDED.metadata
            """,
            (doc_meta["doc_id"], doc_meta.get("title"), doc_meta.get("version"), doc_meta.get("num_pages"), json.dumps(doc_meta.get("metadata", {})))
        )
        # segments
        for s in segments:
            cur.execute(
                f"""
                INSERT INTO segments(segment_id, doc_id, page_no, type, text, bbox, metadata, embedding, deleted)
                VALUES (%s, %s, %s, %s, %s, %s, %s, '{to_pgvector_literal(s.embedding)}', %s)
                ON CONFLICT (segment_id) DO UPDATE SET
                  doc_id = EXCLUDED.doc_id,
                  page_no = EXCLUDED.page_no,
                  type = EXCLUDED.type,
                  text = EXCLUDED.text,
                  bbox = EXCLUDED.bbox,
                  metadata = EXCLUDED.metadata,
                  embedding = EXCLUDED.embedding,
                  deleted = FALSE,
                  updated_at = now()
                """,
                (s.segment_id, s.doc_id, s.page_no, s.type, s.text, json.dumps(s.bbox) if s.bbox else None, json.dumps(s.metadata), s.deleted)
            )

def soft_delete_previous(db: psycopg.Connection, doc_id: str, keep_ids: List[str]) -> None:
    if not keep_ids:
        return
    with db.cursor() as cur:
        cur.execute(
            "UPDATE segments SET deleted = TRUE WHERE doc_id = %s AND segment_id <> ALL(%s)",
            (doc_id, keep_ids)
        )

def run_etl(input_path: str):
    with open(input_path, "r", encoding="utf-8") as f:
        doc = json.load(f)

    segments, doc_meta = build_segments(doc)
    print(f"Built {len(segments)} segments for doc '{doc_meta['doc_id']}'")

    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("SET application_name = 'pdfsearch-etl'")
        upsert(conn, doc_meta, segments)
        soft_delete_previous(conn, doc_meta["doc_id"], [s.segment_id for s in segments])
        conn.commit()
    print("Upsert complete.")

def main():
    ap = argparse.ArgumentParser(description="ETL: ingest parser JSON into Postgres pgvector.")
    ap.add_argument("--input", required=True, help="Path to parser output JSON (ingest/<doc_id>.json)")
    args = ap.parse_args()

    t0 = time.time()
    run_etl(args.input)
    print(f"Done in {time.time() - t0:.2f}s.")

if __name__ == "__main__":
    main()
