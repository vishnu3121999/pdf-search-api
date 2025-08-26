import os, json, math, hashlib
from typing import List, Optional, Dict, Any
from fastapi import FastAPI, Depends, HTTPException, Header
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse, FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from dotenv import load_dotenv
import psycopg
from psycopg_pool import ConnectionPool

# Optional ST
USE_ST = False
try:
    if os.environ.get("EMBEDDINGS_PROVIDER", "hash").lower() == "st":
        from sentence_transformers import SentenceTransformer
        USE_ST = True
except Exception:
    USE_ST = False

load_dotenv()

API_TOKEN = os.environ.get("API_TOKEN", "dev-token-123")
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://pdfuser:pdfpass@localhost:5432/pdfsearch")
EMBEDDINGS_PROVIDER = os.environ.get("EMBEDDINGS_PROVIDER", "hash").lower()
EMBED_DIM = 384

pool = ConnectionPool(conninfo=DATABASE_URL, min_size=1, max_size=10, kwargs={"autocommit": True})

# Embeddings
def hash_embed(text: str, dim: int = EMBED_DIM) -> List[float]:
    vec = [0.0] * dim
    for tok in text.lower().split():
        h = int(hashlib.sha1(tok.encode("utf-8")).hexdigest(), 16)
        idx = h % dim
        vec[idx] += 1.0
    s = math.sqrt(sum(v*v for v in vec)) or 1.0
    return [v / s for v in vec]

ST_MODEL = None
if USE_ST:
    print("Loading Sentence-Transformers model (all-MiniLM-L6-v2) for API...")
    from sentence_transformers import SentenceTransformer
    ST_MODEL = SentenceTransformer("sentence-transformers/all-MiniLM-L6-v2")

def embed_text(text: str) -> List[float]:
    if USE_ST and ST_MODEL is not None:
        vec = ST_MODEL.encode([text], normalize_embeddings=True)[0].tolist()
        if len(vec) != EMBED_DIM:
            raise RuntimeError(f"Model returned dim {len(vec)}, expected {EMBED_DIM}")
        return vec
    return hash_embed(text, EMBED_DIM)

def to_pgvector_literal(vec: List[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

# Security
def require_auth(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if token != API_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid token")
    return True

# Models
class Filters(BaseModel):
    types: Optional[List[str]] = Field(default=None, description="['paragraph','table','image']")
    page_range: Optional[List[int]] = Field(default=None, description="[start, end] inclusive")

class SearchRequest(BaseModel):
    query: str
    filters: Optional[Filters] = None
    top_k: int = 20
    include_snippets: bool = True

class Hit(BaseModel):
    segment_id: str
    type: str
    page_no: int
    score: float
    snippet: Optional[Dict[str, Any]] = None
    bbox: Optional[Dict[str, Any]] = None
    reason: Optional[Dict[str, float]] = None

class SearchResponse(BaseModel):
    doc_id: str
    hits: List[Hit]

app = FastAPI(title="PDF Search API", version="1.0.0")

# Serve UI
app.mount("/ui", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static"), html=True), name="static")




@app.get("/healthz")
def health():
    return {"status":"ok"}

@app.get("/v1/docs/{doc_id}")
def get_doc(doc_id: str, ok=Depends(require_auth)):
    with pool.connection() as conn:
        cur = conn.cursor()
        cur.execute("SELECT doc_id, title, version, num_pages, metadata, created_at FROM documents WHERE doc_id = %s", (doc_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "Document not found")
        doc = {"doc_id": row[0], "title": row[1], "version": row[2], "num_pages": row[3], "metadata": row[4], "created_at": row[5]}
        return doc

@app.post("/v1/docs/{doc_id}/search", response_model=SearchResponse)
def search_doc(doc_id: str, req: SearchRequest, ok=Depends(require_auth)):
    q = req.query.strip()
    if not q:
        raise HTTPException(400, "Empty query")

    qvec = embed_text(q)
    qvec_lit = to_pgvector_literal(qvec)

    # Filters
    types = req.filters.types if req.filters and req.filters.types else ["paragraph","table","image"]
    page_filter = ""
    params = [doc_id, types]
    if req.filters and req.filters.page_range and len(req.filters.page_range) == 2:
        page_filter = "AND page_no BETWEEN %s AND %s"
        params.extend([req.filters.page_range[0], req.filters.page_range[1]])

    k_vec = 100
    k_lex = 100

    with pool.connection() as conn:
        cur = conn.cursor()

        # Vector candidates
        cur.execute(
            f"""
            SELECT segment_id, type, page_no, text, bbox,
                   (embedding <-> '{qvec_lit}') AS dist
            FROM segments
            WHERE doc_id = %s
              AND type = ANY(%s)
              AND deleted = FALSE
              {page_filter}
            ORDER BY embedding <-> '{qvec_lit}'
            LIMIT {k_vec}
            """,
            tuple(params)
        )
        vec_rows = cur.fetchall()

        # Lexical candidates using word_similarity (case-insensitive)
        LEX_MIN = 0.05  # tweak or remove the cutoff line if you like

        sql_lex = f"""
            SELECT
            segment_id, type, page_no, text, bbox,
            word_similarity(lower(%s), lower(text)) AS sim
            FROM segments
            WHERE doc_id = %s
            AND type = ANY(%s)
            AND deleted = FALSE
            {page_filter}
            AND word_similarity(lower(%s), lower(text)) > {LEX_MIN}
            ORDER BY sim DESC
            LIMIT {k_lex}
        """

        # Build params EXACTLY in the order of %s in sql_lex:
        #   1) query for word_similarity
        #   2) doc_id
        #   3) types
        #   4) (optional) page_range start/end if page_filter present
        #   5) query again for the cutoff
        lex_params = [q, doc_id, types]
        if req.filters and req.filters.page_range and len(req.filters.page_range) == 2:
            lex_params += [req.filters.page_range[0], req.filters.page_range[1]]
        lex_params += [q]

        cur.execute(sql_lex, lex_params)
        lex_rows = cur.fetchall()
        print("LEX ROWS:", len(lex_rows), "first:", lex_rows[0] if lex_rows else None)



    # Merge + take MAX(semantic, lexical) as final score
    by_id: Dict[str, Dict[str, Any]] = {}

    # Vector: convert distance to similarity in (0,1], keep the best per segment
    for sid, typ, page, text, bbox, dist in vec_rows:
        sem = 1.0 / (1.0 + float(dist))
        rec = by_id.setdefault(
            sid,
            {"segment_id": sid, "type": typ, "page_no": page, "text": text, "bbox": bbox, "semantic": 0.0, "lexical": 0.0},
        )
        if sem > rec["semantic"]:
            rec["semantic"] = sem

    # Lexical: word_similarity already returns ~0..1
    for sid, typ, page, text, bbox, sim in lex_rows:
        lex = float(sim or 0.0)
        rec = by_id.setdefault(
            sid,
            {"segment_id": sid, "type": typ, "page_no": page, "text": text, "bbox": bbox, "semantic": 0.0, "lexical": 0.0},
        )
        if lex > rec["lexical"]:
            rec["lexical"] = lex

    hits: List[Hit] = []
    for sid, item in by_id.items():
        sem = float(item["semantic"] or 0.0)
        lex = float(item["lexical"] or 0.0)
        final = max(sem, lex)

        snippet = None
        if req.include_snippets:
            text = item["text"] or ""
            idx = text.lower().find(q.lower())
            if idx >= 0:
                start = max(0, idx - 60)
                end = min(len(text), idx + len(q) + 60)
                snippet = {"text": text[start:end], "offsets": [idx, idx + len(q)]}
            else:
                snippet = {"text": text[:160], "offsets": [0, 0]}

        hits.append(
            Hit(
                segment_id=item["segment_id"],
                type=item["type"],
                page_no=item["page_no"],
                score=round(final, 4),
                snippet=snippet,
                bbox=item["bbox"],
                reason={"semantic": round(sem, 4), "lexical": round(lex, 4)},
            )
        )

    # sort by final score; tie-break by higher lexical then semantic (optional)
    hits.sort(key=lambda h: (h.score, h.reason["lexical"], h.reason["semantic"]), reverse=True)
    hits = hits[:max(1, min(req.top_k, 50))]

    return SearchResponse(doc_id=doc_id, hits=hits)
