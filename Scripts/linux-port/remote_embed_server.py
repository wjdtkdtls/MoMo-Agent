#!/usr/bin/env python3
"""Small HTTP speaker-embedding service for cmp170hx (10.8.1.70) CPU.

Used by speech_bridge_buzz.py on the hub (.69) so only model inference is offloaded.
Protocol:
  GET  /health -> {"ok": true, "dim": 192, ...}
  POST /embed  -> body: raw PCM s16le, 16 kHz, mono; response:
                  {"embedding": [192 floats L2-normalized], "dim": 192,
                   "duration_sec": ..., "latency_ms": ...}
If MOMO_EMBED_TOKEN is set, POST /embed requires Authorization: Bearer <token>.
"""
from __future__ import annotations

import argparse
import array
import json
import logging
import math
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SAMPLE_RATE = 16_000
EMBEDDING_DIM = 192
DEFAULT_MODEL = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"


def l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("Speaker embedding has zero or non-finite norm")
    return [value / norm for value in vector]


def pcm_to_samples(pcm: bytes) -> list[float]:
    if len(pcm) % 2:
        raise ValueError("PCM length must be even")
    values = array.array("h")
    values.frombytes(pcm)
    if sys.byteorder != "little":
        values.byteswap()
    return [sample / 32768.0 for sample in values]


class SpeakerModel:
    def __init__(self, model_path: str, threads: int) -> None:
        if not Path(model_path).is_file():
            raise FileNotFoundError(f"Speaker model not found: {model_path}")
        import sherpa_onnx  # imported here so --health failures show a clear message

        config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
            model=model_path, num_threads=max(1, int(threads)), provider="cpu", debug=False
        )
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
        self.dim = int(self.extractor.dim)
        if self.dim != EMBEDDING_DIM:
            raise RuntimeError(f"Model dimension is {self.dim}, expected {EMBEDDING_DIM}")
        self.lock = threading.Lock()
        self.model_path = model_path
        self.threads = max(1, int(threads))

    def embed(self, pcm: bytes) -> tuple[list[float], float]:
        samples = pcm_to_samples(pcm)
        if not samples:
            raise ValueError("Empty audio")
        duration = len(samples) / SAMPLE_RATE
        with self.lock:
            stream = self.extractor.create_stream()
            stream.accept_waveform(SAMPLE_RATE, samples)
            stream.input_finished()
            if not self.extractor.is_ready(stream):
                raise ValueError(f"Audio too short for speaker embedding ({duration:.2f}s)")
            vector = [float(value) for value in self.extractor.compute(stream)]
        if len(vector) != EMBEDDING_DIM:
            raise RuntimeError(f"Model returned {len(vector)} dims, expected {EMBEDDING_DIM}")
        return l2_normalize(vector), duration


def handler_class(model: SpeakerModel, token: str):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            logging.info("%s %s", self.address_string(), fmt % args)

        def send_json(self, status: int, value: dict) -> None:
            payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def fail(self, status: int, code: str, message: str) -> None:
            self.send_json(status, {"error": {"code": code, "message": message}})

        def do_GET(self):
            if self.path.split("?", 1)[0] == "/health":
                self.send_json(200, {
                    "ok": True,
                    "dim": model.dim,
                    "model": model.model_path,
                    "threads": model.threads,
                })
                return
            self.fail(404, "not_found", f"Unknown route: GET {self.path}")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path != "/embed":
                self.fail(404, "not_found", f"Unknown route: POST {path}")
                return
            if token and self.headers.get("Authorization") != "Bearer " + token:
                self.fail(401, "unauthorized", "Unauthorized")
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                size = -1
            if size <= 0 or size > 16_000_000:
                self.fail(400, "invalid_request", "Invalid Content-Length")
                return
            body = self.rfile.read(size)
            try:
                started = time.perf_counter()
                vector, duration = model.embed(body)
                latency_ms = (time.perf_counter() - started) * 1000.0
            except (ValueError, TypeError) as error:
                self.fail(400, "invalid_audio", str(error))
                return
            except Exception as error:  # noqa: BLE001 - return a clear JSON error
                logging.exception("embed failed")
                self.fail(500, "embed_failed", str(error))
                return
            logging.info("embed duration_sec=%.3f latency_ms=%.2f dim=%d", duration, latency_ms, len(vector))
            self.send_json(200, {
                "embedding": vector,
                "dim": len(vector),
                "duration_sec": round(duration, 4),
                "latency_ms": round(latency_ms, 2),
            })

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=12302)
    parser.add_argument("--model", default=str(Path(__file__).resolve().parent / "models" / DEFAULT_MODEL))
    parser.add_argument("--threads", type=int, default=int(os.environ.get("MOMO_EMBED_THREADS", "4")))
    parser.add_argument("--token", default=os.environ.get("MOMO_EMBED_TOKEN", ""))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    try:
        model = SpeakerModel(args.model, args.threads)
    except Exception as error:
        logging.error("Cannot initialize speaker model: %s", error)
        return 1
    server = ThreadingHTTPServer((args.host, args.port), handler_class(model, args.token))
    server.daemon_threads = True
    logging.info(
        "momo-embed listening on %s:%d model=%s dim=%d threads=%d token=%s",
        args.host, args.port, args.model, model.dim, model.threads, bool(args.token),
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
