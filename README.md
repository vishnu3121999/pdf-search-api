# PDF Search 

This local version uses:
- Local **Postgres** (with `pgvector` + `pg_trgm`)
- **ETL CLI** (Python) to ingest parser JSON
- **FastAPI** Search API (Bearer-token protected)
- Simple **HTML UI** to query a doc
- Sample document JSONs under `ingest/*.json`


---

## Quick Start

### 1) Prereqs
- Docker + Docker Compose
- Python 3.10+ (only needed if you run ETL/API outside containers)

### 2) Configure env
Copy and edit env:
```bash
cp .env.example .env
# Optionally change API_TOKEN and DATABASE_URL
```

### 3) Start Postgres
```bash
docker compose up -d db
# First boot will initialize DB and extensions
```

### 4) (Optional) Inspect DB
Open Adminer: http://localhost:8080
- System: PostgreSQL
- Server: db
- User: pdfuser
- Password: pdfpass
- Database: pdfsearch

### 5) Ingest sample doc (ETL)

```bash
docker compose run --rm -e DATABASE_URL=postgresql://pdfuser:pdfpass@db:5432/pdfsearch etl python etl/etl.py --input ingest/chem101_big.json
```



### 6) Start API + UI

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r api/requirements.txt
uvicorn api.app:app --reload --port 8000
```

### 7) Open the UI
Visit http://localhost:8000
- Use `doc_id = net101_big`
- Try queries like: `VLAN`, `less access`

### 8) Test the API (secure)
Add header: `Authorization: Bearer dev-token-123` (matches `.env.example`)
- Swagger docs at: http://localhost:8000/docs

---

## Project Structure

```
/api        # FastAPI service (serves UI too)
/etl        # Python CLI to ingest JSON
/db         # Schema + init script
/ingest     # Sample parser JSON (chem101.json)
/docs       # OpenAPI spec (static)
docker-compose.yml
.env.example
README.md
```

---

## Embeddings Providers

- `st`: Sentence-Transformers (`all-MiniLM-L6-v2`) 384-dim. Set `EMBEDDINGS_PROVIDER=st` in `.env` and install:
  - In `etl/requirements.txt`: `sentence-transformers`, `torch`
  - In `api/requirements.txt`: `sentence-transformers`, `torch`

> The DB schema fixes dimension at 384. If you change models, keep 384-dim to avoid migrations.

---

## Notes

- DB init runs only on first boot. If you change `db/init.sql`, remove the persistent volume at `db/pgdata/` and start again.
- For a clean slate: `docker compose down -v` (removes volumes), then `docker compose up -d db`.

---

## License
MIT (for challenge/demo purposes)
