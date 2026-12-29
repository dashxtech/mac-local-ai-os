"""The built-in embedding model as its own small process (bge-m3 on MLX).

    python embed_worker.py <model folder> <port>

Needs only mlx and tokenizers. Speaks the OpenAI embeddings API on 127.0.0.1:
GET /v1/models and POST /v1/embeddings. Exits when the app that started it is
gone. bge-m3 is an XLM-RoBERTa encoder; its dense vector is the first (CLS)
token of the last layer, normalized, and needs no "query:" prefix.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import mlx.core as mx
import mlx.nn as nn

NAME = "bge-m3"
MAX_TOKENS = 8192
BATCH_TOKENS = 16384      # padded tokens computed at once: bounds the memory
MAX_BODY = 32 * 1024 * 1024


class Attention(nn.Module):
    def __init__(self, dims, heads):
        super().__init__()
        self.heads = heads
        self.query, self.key, self.value = (nn.Linear(dims, dims) for _ in range(3))
        self.out = nn.Linear(dims, dims)

    def __call__(self, x, mask):
        b, n, d = x.shape
        q, k, v = (f(x).reshape(b, n, self.heads, -1).transpose(0, 2, 1, 3)
                   for f in (self.query, self.key, self.value))
        y = mx.fast.scaled_dot_product_attention(q, k, v, scale=(d // self.heads) ** -0.5, mask=mask)
        return self.out(y.transpose(0, 2, 1, 3).reshape(b, n, d))


class Layer(nn.Module):
    def __init__(self, dims, heads, hidden, eps):
        super().__init__()
        self.attention = Attention(dims, heads)
        self.norm1 = nn.LayerNorm(dims, eps=eps)
        self.up, self.down = nn.Linear(dims, hidden), nn.Linear(hidden, dims)
        self.norm2 = nn.LayerNorm(dims, eps=eps)

    def __call__(self, x, mask):
        x = self.norm1(x + self.attention(x, mask))
        return self.norm2(x + self.down(nn.gelu(self.up(x))))


class Encoder(nn.Module):
    def __init__(self, c):
        super().__init__()
        dims, eps = c["hidden_size"], c.get("layer_norm_eps", 1e-5)
        self.pad = c.get("pad_token_id", 1)
        self.words = nn.Embedding(c["vocab_size"], dims)
        self.positions = nn.Embedding(c["max_position_embeddings"], dims)
        self.types = nn.Embedding(c.get("type_vocab_size", 1), dims)
        self.norm = nn.LayerNorm(dims, eps=eps)
        self.layers = [Layer(dims, c["num_attention_heads"], c["intermediate_size"], eps)
                       for _ in range(c["num_hidden_layers"])]

    def __call__(self, ids, real):
        """ids: (batch, tokens) padded on the right; real: True where a token is."""
        places = mx.where(real, mx.arange(ids.shape[1])[None] + self.pad + 1, self.pad)
        x = self.norm(self.words(ids) + self.positions(places) + self.types(mx.zeros_like(ids)))
        mask = real[:, None, None, :]
        for layer in self.layers:
            x = layer(x, mask)
        first = x[:, 0].astype(mx.float32)
        return first / mx.linalg.norm(first, axis=-1, keepdims=True)


# names in the published weights -> names above
RENAME = (("embeddings.word_embeddings.", "words."), ("embeddings.position_embeddings.", "positions."),
          ("embeddings.token_type_embeddings.", "types."), ("embeddings.LayerNorm.", "norm."),
          ("encoder.layer.", "layers."), (".attention.self.", ".attention."),
          (".attention.output.dense.", ".attention.out."), (".attention.output.LayerNorm.", ".norm1."),
          (".intermediate.dense.", ".up."), (".output.dense.", ".down."), (".output.LayerNorm.", ".norm2."))


def rename(key):
    key = key.removeprefix("roberta.").removeprefix("model.")
    for old, new in RENAME:
        key = key.replace(old, new)
    return key


class Embedder:
    def __init__(self, folder):
        from tokenizers import Tokenizer
        folder = Path(folder)
        self.config = json.loads((folder / "config.json").read_text())
        self.model = Encoder(self.config)
        weights = {rename(k): v for k, v in mx.load(str(folder / "model.safetensors")).items()
                   if "position_ids" not in k and "pooler" not in k}
        self.model.load_weights(list(weights.items()))
        self.model.eval()
        mx.eval(self.model.parameters())
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(min(MAX_TOKENS, self.config["max_position_embeddings"] - self.model.pad - 1))

    def batches(self, lengths):
        """Texts of similar length together, so little is wasted on padding."""
        batch = []
        for i in sorted(range(len(lengths)), key=lambda i: lengths[i]):
            if batch and lengths[i] * (len(batch) + 1) > BATCH_TOKENS:
                yield batch
                batch = []
            batch.append(i)
        if batch:
            yield batch

    def embed(self, texts):
        tokens = [e.ids for e in self.tokenizer.encode_batch(texts)]
        out = [None] * len(texts)
        for batch in self.batches([len(t) for t in tokens]):
            width = max(len(tokens[i]) for i in batch)
            ids = mx.array([tokens[i] + [self.model.pad] * (width - len(tokens[i])) for i in batch])
            real = mx.array([[True] * len(tokens[i]) + [False] * (width - len(tokens[i])) for i in batch])
            for i, vector in zip(batch, self.model(ids, real).tolist()):
                out[i] = vector
        mx.clear_cache()
        return out, sum(len(t) for t in tokens)


def handler(embedder):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *args):
            pass

        def answer(self, code, data):
            body = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def problem(self, code, text):
            self.answer(code, {"error": {"message": text}})

        def do_GET(self):
            if self.path != "/v1/models":
                return self.problem(404, "not found")
            self.answer(200, {"object": "list", "data": [{"id": NAME, "object": "model", "owned_by": "laios"}]})

        def do_POST(self):
            if self.path != "/v1/embeddings":
                return self.problem(404, "not found")
            try:
                size = int(self.headers.get("Content-Length") or 0)
                if not 0 < size <= MAX_BODY:
                    return self.problem(413, "The request is empty or too large")
                texts = json.loads(self.rfile.read(size)).get("input")
            except (ValueError, AttributeError):
                return self.problem(400, "Not a JSON object")
            texts = [texts] if isinstance(texts, str) else texts
            if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
                return self.problem(400, "input must be a text or a list of texts")
            try:
                vectors, used = embedder.embed(texts)
            except Exception as exc:  # noqa: BLE001 - keep serving after one bad request
                print(f"embedding failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                return self.problem(500, "The embedding model could not compute this")
            self.answer(200, {"object": "list", "model": NAME, "usage": {"prompt_tokens": used, "total_tokens": used},
                              "data": [{"object": "embedding", "index": i, "embedding": v}
                                       for i, v in enumerate(vectors)]})
    return Handler


def exit_with(parent):
    while os.getppid() == parent:
        time.sleep(2)
    os._exit(0)


def main():
    folder, port = sys.argv[1], int(sys.argv[2])
    threading.Thread(target=exit_with, args=(os.getppid(),), daemon=True).start()
    embedder = Embedder(folder)
    # one request at a time, on the thread that loaded the model
    HTTPServer(("127.0.0.1", port), handler(embedder)).serve_forever()


if __name__ == "__main__":
    main()
