"""Organisational memory with vector search (pgvector)."""
import hashlib
import math
import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .models import EMBED_DIM, Memory

LAYERS = ["company", "agent", "shared", "conversation", "campaign", "failed_strategy",
          "brand", "commercial", "feedback"]
FOUNDER_ONLY = {"company", "brand", "commercial", "feedback"}  # agents cannot write these


def embed(text: str) -> list[float]:
    """Local hashed bag-of-words embedding: free and private; lexical rather than semantic."""
    vec = [0.0] * EMBED_DIM
    for word in re.findall(r"[a-z0-9]{3,}", text.lower()):
        h = int.from_bytes(hashlib.blake2b(word.rstrip("s").encode(), digest_size=4).digest(), "big")
        vec[h % EMBED_DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    if not any(vec):
        vec[0] = 1.0
    return [v / norm for v in vec]


def remember(db: Session, layer: str, title: str, content: str, *, agent: str | None = None,
             trusted: bool = True, source: str = "") -> Memory:
    if layer not in LAYERS:
        raise ValueError(f"unknown memory layer {layer}")
    existing = db.query(Memory).filter_by(layer=layer, agent=agent, title=title[:300]).first()
    item = existing or Memory(layer=layer, agent=agent, title=title[:300])
    item.content, item.trusted, item.source = content[:20000], trusted, source
    item.embedding = embed(f"{title} {content}")
    db.add(item)
    db.flush()
    return item


def search(db: Session, query: str, *, layers: list[str] | None = None, agent: str | None = None,
           limit: int = 6) -> list[Memory]:
    stmt = select(Memory).where(or_(Memory.agent.is_(None), Memory.agent == agent))
    if layers:
        stmt = stmt.where(Memory.layer.in_(layers))
    return list(db.execute(stmt.order_by(Memory.embedding.cosine_distance(embed(query))).limit(limit)).scalars())


SEED = [
    ("company", "About Diona",
     "Diona Digital Labs offers an AI-powered virtual try-on platform: AI apparel and saree virtual try-ons, "
     "QR-based virtual try-on experiences, AI-powered retail standees and kiosks, digital shopping experiences "
     "for boutiques and fashion retailers, and customised AI automation. Websites: https://www.trydiona.com and "
     "https://go.trydiona.com"),
    ("company", "Target customers",
     "Saree boutiques, premium clothing stores, men's fashion retailers, bridal wear stores, fashion designers, "
     "shopping malls and apparel e-commerce businesses. Prioritise Chennai, Bengaluru and other major Indian "
     "cities; international expansion later."),
    ("brand", "Brand guidelines",
     "Premium, authentic, fashion-first. Prefer real product demonstrations and authorised garment images. No "
     "generic AI look, no clutter, no exaggerated claims, no repetitive templates."),
    ("commercial", "Commercial policy",
     "No pricing has been approved yet. Never state prices, discounts, testimonials, customer names or "
     "guarantees. Escalate pricing, contracts, payments and legal matters to the founder."),
]


def seed(db: Session):
    for layer, title, content in SEED:
        if not db.query(Memory).filter_by(layer=layer, title=title).first():
            remember(db, layer, title, content, source="seed: founder brief")
