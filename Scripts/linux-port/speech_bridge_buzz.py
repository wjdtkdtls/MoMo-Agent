#!/usr/bin/env python3
"""MacSpeechHTTPServer-compatible speech bridge for Linux, backed by BuzzASR.

The Python runtime (`Apps/MacApp/Context/audio_pipeline.py:MacSpeechBridgeClient`) talks to
`127.0.0.1:<port+4>` over HTTP with the runtime api-key as a Bearer token. This script keeps
that contract on Linux: ffmpeg decodes audio to 16 kHz mono, an energy VAD stands in for
Silero, and `/v1/transcribe` on BuzzASR stands in for MOSS-Transcribe-Diarize.

Shortcut: no speaker separation (every segment is S01), no voiceprint embeddings, no AudioSet
acoustic tags. Upgrade to a MOSS/ONNX or ReDimNet backend behind the same routes; see
docs/linux-port/speech-pipeline.md.
"""
from __future__ import annotations

import argparse
import array
import io
import json
import logging
import math
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 480  # 30 ms
BUZZ_URL = os.environ.get("BUZZASR_URL", "http://10.8.1.70:12301/v1/transcribe")


def decode_pcm(path: str) -> bytes:
    process = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"],
        capture_output=True,
    )
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", "replace").strip()[:300]
        raise ValueError(f"Cannot decode audio {path}: {detail}")
    return process.stdout


def pcm_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buffer.getvalue()


def samples_of(pcm: bytes) -> array.array:
    values = array.array("h")
    values.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder != "little":
        values.byteswap()
    return values


def frame_levels_db(pcm: bytes) -> list[float]:
    values = samples_of(pcm)
    levels: list[float] = []
    for start in range(0, len(values) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        frame = values[start : start + FRAME_SAMPLES]
        rms = math.sqrt(sum(sample * sample for sample in frame) / FRAME_SAMPLES)
        levels.append(20.0 * math.log10(max(rms, 1.0) / 32768.0))
    return levels


def overall_rms_db(pcm: bytes) -> float:
    values = samples_of(pcm)
    if not values:
        return -90.0
    rms = math.sqrt(sum(sample * sample for sample in values) / len(values))
    return 20.0 * math.log10(max(rms, 1.0) / 32768.0)


def detect_speech(pcm: bytes) -> dict:
    """Energy VAD with a floor-relative threshold, gap merge and minimum interval length."""
    duration = len(samples_of(pcm)) / SAMPLE_RATE
    levels = frame_levels_db(pcm)
    intervals: list[dict] = []
    if levels:
        ordered = sorted(levels)
        floor = ordered[min(len(ordered) - 1, max(0, int(len(ordered) * 0.1) - 1))]
        peak = max(levels)
        threshold = max(floor + 10.0, -50.0)
        active = [level > threshold for level in levels]
        min_gap_frames = int(0.40 * SAMPLE_RATE / FRAME_SAMPLES)
        min_run_frames = int(0.25 * SAMPLE_RATE / FRAME_SAMPLES)
        start = None
        end = None
        for index, flag in enumerate(active):
            if flag:
                if start is None:
                    start = index
                end = index + 1
            elif start is not None and index - end >= min_gap_frames:
                if end - start >= min_run_frames:
                    intervals.append({"start_sec": round(start * FRAME_SAMPLES / SAMPLE_RATE, 3),
                                      "end_sec": round(end * FRAME_SAMPLES / SAMPLE_RATE, 3)})
                start = end = None
        if start is not None and end - start >= min_run_frames:
            intervals.append({"start_sec": round(start * FRAME_SAMPLES / SAMPLE_RATE, 3),
                              "end_sec": round(end * FRAME_SAMPLES / SAMPLE_RATE, 3)})
        snr = max(0.0, peak - floor)
    else:
        snr = 0.0
    speech_seconds = sum(item["end_sec"] - item["start_sec"] for item in intervals)
    return {
        "duration_sec": round(duration, 3),
        "speech_seconds": round(speech_seconds, 3),
        "intervals": intervals,
        "has_speech": bool(intervals),
        "rms_db": round(overall_rms_db(pcm), 2),
        "snr_db": round(snr, 2),
        "engine": "energy-vad",
    }


class BuzzClient:
    def __init__(self, url: str, timeout: float = 300.0) -> None:
        self.url = url
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def transcribe(self, pcm: bytes) -> dict:
        request = urllib.request.Request(
            self.url,
            data=pcm_wav(pcm),
            headers={"Content-Type": "audio/wav"},
            method="POST",
        )
        with self.opener.open(request, timeout=self.timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("BuzzASR returned a non-object response")
        return payload


def transcribe_window(client: BuzzClient, pcm: bytes) -> dict:
    started = time.perf_counter()
    result = client.transcribe(pcm)
    elapsed = time.perf_counter() - started
    duration = len(samples_of(pcm)) / SAMPLE_RATE
    raw_text = str(result.get("text") or "")
    segments: list[dict] = []
    for entry in result.get("segments") or []:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        start = float(entry.get("start") or 0.0)
        end = float(entry.get("end") or start)
        segments.append({
            "start_sec": round(start, 3),
            "end_sec": round(max(end, start + 0.05), 3),
            "speaker_tag": "S01",
            "text": text,
        })
    if not segments and raw_text.strip():
        segments.append({"start_sec": 0.0, "end_sec": round(duration, 3), "speaker_tag": "S01",
                         "text": raw_text.strip()})
    return {
        "segments": segments,
        "speaker_embeddings": [],
        "raw_text": raw_text,
        "duration_sec": round(duration, 3),
        "encode_sec": 0.0,
        "decode_sec": round(elapsed, 3),
        "total_sec": round(elapsed, 3),
        "generated_tokens": 0,
        "possibly_truncated": False,
        "retried_with_bisection": False,
        "accelerator_mask": 0,
    }


class Bridge:
    def __init__(self, token: str, buzz_url: str) -> None:
        self.token = token
        self.buzz = BuzzClient(buzz_url)
        self.last_used = time.time()

    def health(self) -> dict:
        return {
            "models_root": "buzzasr+energy-vad",
            "silero_available": True,
            "moss_available": True,
            "redimnet_available": False,
            "audio_set_available": False,
            "sound_analysis_available": False,
            "silero_loaded": True,
            "moss_loaded": True,
            "redimnet_loaded": False,
            "audio_set_loaded": False,
            "moss_accelerator_mask": 0,
            "redimnet_accelerator_mask": 0,
            "idle_eviction_seconds": 0,
            "last_used_unix": self.last_used,
            "thermal_state": "nominal",
            "engine": "buzzasr+energy-vad",
            "buzz_url": self.buzz.url,
        }


def handler_class(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            logging.info("%s %s", self.address_string(), fmt % args)

        def body(self) -> bytes:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 0 or size > 8_000_000:
                raise ValueError("Request body too large")
            return self.rfile.read(size) if size else b""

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
            path = urlsplit(self.path).path
            if path == "/internal/v1/health":
                self.send_json(200, bridge.health())
                return
            self.fail(404, "not_found", f"Unknown route: GET {path}")

        def do_POST(self):
            path = urlsplit(self.path).path
            if bridge.token:
                if self.headers.get("Authorization") != "Bearer " + bridge.token:
                    self.fail(401, "unauthorized", "Unauthorized")
                    return
            try:
                request = json.loads(self.body().decode("utf-8") or "{}")
                if not isinstance(request, dict):
                    raise ValueError("Request body must be a JSON object")
                bridge.last_used = time.time()
                if path == "/internal/v1/vad":
                    pcm = decode_pcm(str(request["audio_path"]))
                    self.send_json(200, {**detect_speech(pcm), "acoustic": None})
                elif path == "/internal/v1/acoustic":
                    # No AudioSet model on Linux: report zero windows so the pipeline marks it skipped.
                    pcm = decode_pcm(str(request["audio_path"]))
                    self.send_json(200, {
                        "engine": "none",
                        "duration_sec": round(len(samples_of(pcm)) / SAMPLE_RATE, 3),
                        "total_windows": 0,
                        "elapsed_ms": 0,
                        "speech_ratio": 0.0,
                        "music_ratio": 0.0,
                        "bgm_dominant": False,
                        "media_likely": False,
                        "tags": [],
                        "scene_hints": [],
                    })
                elif path == "/internal/v1/transcribe-window":
                    paths = request.get("audio_paths") or []
                    if not paths:
                        raise ValueError("audio_paths must not be empty")
                    pcm = b"".join(decode_pcm(str(item)) for item in paths)
                    self.send_json(200, transcribe_window(bridge.buzz, pcm))
                elif path == "/internal/v1/dictate":
                    pcm = decode_pcm(str(request["audio_path"]))
                    started = time.perf_counter()
                    result = bridge.buzz.transcribe(pcm)
                    self.send_json(200, {
                        "text": str(result.get("text") or ""),
                        "duration_sec": round(len(samples_of(pcm)) / SAMPLE_RATE, 3),
                        "elapsed_sec": round(time.perf_counter() - started, 3),
                    })
                elif path == "/internal/v1/embed":
                    self.fail(501, "not_implemented", "Speaker embeddings are not implemented by the BuzzASR bridge")
                elif path == "/internal/v1/unload":
                    self.send_json(200, {"ok": True})
                else:
                    self.fail(404, "not_found", f"Unknown route: POST {path}")
            except urllib.error.HTTPError as error:
                self.fail(503, "speech_unavailable", f"BuzzASR HTTP {error.code}")
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
                self.fail(503, "speech_unavailable", str(error))
            except (KeyError, TypeError, ValueError) as error:
                self.fail(422, "invalid_request", str(error))
            except Exception as error:  # keep the client contract explicit instead of dropping the connection
                logging.exception("speech bridge request failed")
                self.fail(500, "speech_error", str(error))

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--data-dir", type=Path, help="Read the runtime api-key from <data-dir>/api-key")
    parser.add_argument("--token", default=os.environ.get("MOMO_SPEECH_TOKEN", ""))
    parser.add_argument("--buzz-url", default=BUZZ_URL)
    parser.add_argument("--selftest", action="store_true", help="Check ffmpeg/BuzzASR and exit")
    args = parser.parse_args()

    if args.selftest:
        probe = pcm_wav(bytes(FRAME_SAMPLES * 2 * 2))
        result = BuzzClient(args.buzz_url, timeout=15).transcribe(probe)
        print(json.dumps({"ffmpeg": subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode == 0,
                          "buzz_ok": isinstance(result, dict), "buzz_url": args.buzz_url}, ensure_ascii=False))
        return 0

    token = args.token
    if not token and args.data_dir:
        token = (args.data_dir / "api-key").read_text(encoding="utf-8").strip()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), handler_class(Bridge(token, args.buzz_url)))
    server.daemon_threads = True
    logging.info("Linux speech bridge (BuzzASR) listening on %s:%d, buzz=%s", args.host, args.port, args.buzz_url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
