"""166F/G/H: hybrid search (BM25 + vectors, reciprocal rank fusion) and
the RAG context with numbered sources for citations."""
import asyncio

from app.knowledge import embed, store

RRF_K = 60
QUERY_TIMEOUT = 30    # a chat does not wait longer for the embedding engine


async def search(collection_ids, query, k=6, mode="hybrid"):
    cids = [c for c in collection_ids if store.get_collection(c)]
    if not cids or not query.strip():
        return []
    ranked = {}

    def add(results, weight=1.0):
        for rank, (cid_, score) in enumerate(results):
            ranked.setdefault(cid_, {"rrf": 0.0, "lexical": None, "semantic": None})
            ranked[cid_]["rrf"] += weight / (RRF_K + rank + 1)

    if mode in ("hybrid", "lexical"):
        lex = store.fts_search(cids, query, 40)
        add(lex)
        for cid_, s in lex:
            ranked[cid_]["lexical"] = round(s, 3)
    if mode in ("hybrid", "semantic") and embed.enabled():
        try:
            qv = (await asyncio.wait_for(embed.embed([query]), QUERY_TIMEOUT))[0]
        except (embed.EmbeddingError, asyncio.TimeoutError):
            qv = None      # keyword results still come back
        if qv:
            sem = []
            for cid in cids:
                if store.get_collection(cid)["embedding_model"] != embed.model_name():
                    continue      # vectors of another model
                sem += store.vector_search(cid, qv, 40)
            sem.sort(key=lambda x: -x[1])
            add(sem[:40])
            for cid_, s in sem[:40]:
                ranked[cid_]["semantic"] = round(s, 3)
    best = sorted(ranked, key=lambda i: -ranked[i]["rrf"])[:k]
    rows = store.chunks_by_id(best)
    out = []
    for i in best:
        if i in rows:
            out.append({**rows[i], "score": round(ranked[i]["rrf"], 5),
                        "lexical": ranked[i]["lexical"], "semantic": ranked[i]["semantic"]})
    return out


def cite_label(hit):
    lines = f":{hit['start_line']}-{hit['end_line']}" if hit.get("start_line") else ""
    return f"{hit['title']}{lines}"


def rag_context(hits, max_chars=24000):
    """System message text with numbered sources [1]..[n]."""
    parts, used, total = [], [], 0
    for n, h in enumerate(hits, 1):
        block = f"[{n}] {cite_label(h)}\n{h['text']}"
        if total + len(block) > max_chars:
            break
        parts.append(block)
        used.append({"n": n, "title": h["title"], "source": h["source"],
                     "source_type": h["source_type"], "start_line": h.get("start_line"),
                     "end_line": h.get("end_line"), "collection_id": h["collection_id"],
                     "snippet": h["text"][:300]})
        total += len(block)
    if not parts:
        return None, []
    text = ("Use the following knowledge base excerpts to answer. Cite them with their "
            "numbers in square brackets, e.g. [1] or [2][3]. If they do not contain the "
            "answer, say so and answer from general knowledge, clearly marked.\n\n"
            + "\n\n".join(parts))
    return text, used
