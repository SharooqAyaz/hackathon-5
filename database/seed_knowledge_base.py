"""
Seed the knowledge_base table from product-docs.md.

Usage:
    python -m database.seed_knowledge_base

Requires:
    DATABASE_URL and OPENAI_API_KEY env vars set
"""

import os
import asyncio
import json
import re
import asyncpg
import structlog
from pathlib import Path
from openai import OpenAI

log = structlog.get_logger()

DOCS_PATH    = Path(__file__).parent.parent / "context" / "product-docs.md"
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://flowforge:flowforge_dev_pw@localhost:5432/flowforge_crm")
OPENAI_KEY   = os.environ.get("OPENAI_API_KEY", "")

openai_client = OpenAI(api_key=OPENAI_KEY)

EMBED_MODEL  = "text-embedding-3-small"
EMBED_DIMS   = 1536
CHUNK_SIZE   = 800    # characters per chunk (approx 200 tokens)
CHUNK_OVERLAP= 100


# ── Text chunker ──────────────────────────────────────────────

def chunk_markdown(text: str) -> list[dict]:
    """
    Split markdown into semantic chunks by heading.
    Returns list of {title, content, category} dicts.
    """
    chunks = []
    current_title    = "Overview"
    current_category = "general"
    current_lines    = []

    for line in text.split("\n"):
        if line.startswith("# "):
            if current_lines:
                chunks.append(_make_chunk(current_title, current_category, current_lines))
            current_title    = line.lstrip("# ").strip()
            current_category = _infer_category(current_title)
            current_lines    = []
        elif line.startswith("## "):
            if current_lines:
                chunks.append(_make_chunk(current_title, current_category, current_lines))
            current_title = line.lstrip("# ").strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        chunks.append(_make_chunk(current_title, current_category, current_lines))

    # Sub-chunk any chunk that's too long
    final = []
    for chunk in chunks:
        if len(chunk["content"]) <= CHUNK_SIZE:
            final.append(chunk)
        else:
            sub = _sub_chunk(chunk)
            final.extend(sub)

    log.info("chunked_docs", total_chunks=len(final))
    return final


def _make_chunk(title: str, category: str, lines: list) -> dict:
    content = "\n".join(lines).strip()
    return {"title": title, "category": category, "content": content}


def _sub_chunk(chunk: dict) -> list[dict]:
    """Break a large chunk into overlapping sub-chunks."""
    text   = chunk["content"]
    subs   = []
    start  = 0
    idx    = 0
    while start < len(text):
        end = start + CHUNK_SIZE
        subs.append({
            "title":    f"{chunk['title']} (part {idx + 1})",
            "category": chunk["category"],
            "content":  text[start:end],
        })
        start += CHUNK_SIZE - CHUNK_OVERLAP
        idx += 1
    return subs


def _infer_category(title: str) -> str:
    t = title.lower()
    if any(k in t for k in ["billing", "invoice", "payment", "plan", "pricing"]):
        return "billing"
    if any(k in t for k in ["api", "webhook", "integration", "zapier", "oauth"]):
        return "integrations"
    if any(k in t for k in ["workflow", "automation", "trigger", "action"]):
        return "workflows"
    if any(k in t for k in ["export", "import", "csv", "data"]):
        return "data_management"
    if any(k in t for k in ["login", "password", "auth", "sso", "2fa", "mfa"]):
        return "authentication"
    if any(k in t for k in ["account", "team", "member", "permission", "role"]):
        return "account_management"
    return "general"


# ── Embedding ─────────────────────────────────────────────────

def get_embedding(text: str) -> list[float]:
    resp = openai_client.embeddings.create(
        model = EMBED_MODEL,
        input = text[:8000],   # Token limit guard
    )
    return resp.data[0].embedding


# ── DB seeding ────────────────────────────────────────────────

async def seed(docs_path: Path = DOCS_PATH):
    if not docs_path.exists():
        log.error("docs_not_found", path=str(docs_path))
        return

    text   = docs_path.read_text(encoding="utf-8")
    chunks = chunk_markdown(text)

    conn = await asyncpg.connect(DATABASE_URL)

    try:
        # Clear existing KB entries from docs
        await conn.execute("DELETE FROM knowledge_base WHERE category != 'custom'")
        log.info("cleared_existing_kb")

        inserted = 0
        for i, chunk in enumerate(chunks):
            if not chunk["content"].strip():
                continue

            log.info("embedding_chunk", idx=i, title=chunk["title"][:60])
            try:
                embedding = get_embedding(chunk["content"])
            except Exception as e:
                log.error("embedding_failed", chunk=chunk["title"], error=str(e))
                continue

            # pgvector expects a list; asyncpg serialises it via the vector extension
            await conn.execute(
                """
                INSERT INTO knowledge_base (title, content, category, embedding)
                VALUES ($1, $2, $3, $4::vector)
                ON CONFLICT DO NOTHING
                """,
                chunk["title"],
                chunk["content"],
                chunk["category"],
                json.dumps(embedding),
            )
            inserted += 1

        log.info("seed_complete", inserted=inserted, total=len(chunks))

    finally:
        await conn.close()


if __name__ == "__main__":
    import structlog
    structlog.configure(
        processors=[
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.dev.ConsoleRenderer(),
        ]
    )
    asyncio.run(seed())
