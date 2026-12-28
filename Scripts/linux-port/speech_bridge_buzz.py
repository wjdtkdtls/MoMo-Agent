#!/usr/bin/env python3
"""MacSpeechHTTPServer-compatible speech bridge for Linux, backed by BuzzASR.

The Python runtime (`Apps/MacApp/Context/audio_pipeline.py:MacSpeechBridgeClient`) talks to
`127.0.0.1:<port+4>` over HTTP with the runtime api-key as a Bearer token. This script keeps
that contract on Linux: ffmpeg decodes audio to 16 kHz mono, an energy VAD stands in for
Silero, and `/v1/transcribe` on BuzzASR stands in for MOSS-Transcribe-Diarize.

Speaker embeddings (`/internal/v1/embed`) use sherpa-onnx 3D-Speaker CAM++ (192-d, L2-normalized)
on CPU instead of CoreML ReDimNet2+. Shortcut: no speaker separation in transcripts (every segment
is S01) and no AudioSet acoustic tags. See docs/linux-port/speech-pipeline.md.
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
import threading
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
EMBEDDING_DIM = 192
DEFAULT_SPEAKER_MODEL = "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"


class SpeakerModelUnavailable(RuntimeError):
    pass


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


def slice_pcm(pcm: bytes, start_sec: float, end_sec: float) -> bytes:
    total = len(samples_of(pcm)) / SAMPLE_RATE
    start = max(0.0, min(total, float(start_sec)))
    end = max(0.0, min(total, float(end_sec)))
    if end <= start:
        return b""
    return pcm[int(round(start * SAMPLE_RATE)) * 2 : int(round(end * SAMPLE_RATE)) * 2]


def float_samples(pcm: bytes) -> list[float]:
    return [sample / 32768.0 for sample in samples_of(pcm)]


def l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    if not norm or not math.isfinite(norm):
        raise ValueError("Speaker embedding has zero or non-finite norm")
    return [value / norm for value in vector]


def clean_speech_pcm(pcm: bytes) -> tuple[bytes, dict]:
    detection = detect_speech(pcm)
    parts = [slice_pcm(pcm, item["start_sec"], item["end_sec"]) for item in detection.get("intervals") or []]
    return b"".join(parts), detection


def create_speaker_extractor(model_path: str, num_threads: int):
    if not model_path or not Path(model_path).is_file():
        raise SpeakerModelUnavailable(f"Speaker embedding model not found: {model_path}")
    try:
        import sherpa_onnx
    except Exception as error:  # noqa: BLE001 - surface a clear 503 instead of 501/500
        raise SpeakerModelUnavailable(f"sherpa_onnx is not installed: {error}") from error
    config = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
        model=str(model_path),
        num_threads=max(1, int(num_threads)),
        provider="cpu",
        debug=False,
    )
    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(config)
    if int(extractor.dim) != EMBEDDING_DIM:
        raise SpeakerModelUnavailable(
            f"Speaker embedding model dimension is {extractor.dim}, expected {EMBEDDING_DIM}"
        )
    return extractor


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
    def __init__(
        self,
        token: str,
        buzz_url: str,
        *,
        speaker_model: str,
        speaker_threads: int = 2,
        embed_url: str = "",
        embed_token: str = "",
        embed_timeout: float = 30.0,
    ) -> None:
        self.token = token
        self.buzz = BuzzClient(buzz_url)
        self.last_used = time.time()
        self.speaker_model = speaker_model
        self.speaker_threads = max(1, int(speaker_threads))
        self.embed_url = embed_url.strip()
        self.embed_token = embed_token
        self.embed_timeout = float(embed_timeout)
        self._remote_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._extractor = None
        self._embed_lock = threading.Lock()

    def _speaker_model_available(self) -> bool:
        return bool(self.speaker_model) and Path(self.speaker_model).is_file()

    def _get_extractor(self):
        if self._extractor is None:
            self._extractor = create_speaker_extractor(self.speaker_model, self.speaker_threads)
        return self._extractor

    def _embed_local(self, pcm: bytes) -> list[float]:
        extractor = self._get_extractor()
        stream = extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, float_samples(pcm))
        stream.input_finished()
        if not extractor.is_ready(stream):
            raise ValueError("Audio too short for speaker embedding")
        vector = [float(value) for value in extractor.compute(stream)]
        if len(vector) != EMBEDDING_DIM:
            raise RuntimeError(f"Speaker embedding model returned {len(vector)} dims, expected {EMBEDDING_DIM}")
        return l2_normalize(vector)

    def _embed_remote(self, pcm: bytes) -> tuple[list[float], dict]:
        headers = {"Content-Type": "application/octet-stream"}
        if self.embed_token:
            headers["Authorization"] = "Bearer " + self.embed_token
        request = urllib.request.Request(self.embed_url, data=pcm, headers=headers, method="POST")
        started = time.perf_counter()
        with self._remote_opener.open(request, timeout=self.embed_timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        http_ms = (time.perf_counter() - started) * 1000.0
        if not isinstance(payload, dict) or not isinstance(payload.get("embedding"), list):
            raise ValueError("Remote embed service returned no embedding")
        vector = [float(value) for value in payload["embedding"]]
        if len(vector) != EMBEDDING_DIM:
            raise ValueError(f"Remote embed returned {len(vector)} dims, expected {EMBEDDING_DIM}")
        return l2_normalize(vector), {
            "source": "remote",
            "remote_ms": payload.get("latency_ms"),
            "http_ms": round(http_ms, 2),
        }

    def _embed_vector(self, pcm: bytes) -> tuple[list[float], dict]:
        if self.embed_url:
            try:
                return self._embed_remote(pcm)
            except Exception as error:  # noqa: BLE001 - fall back to the local model if present
                logging.warning("Remote speaker embedding failed (%s): %s", self.embed_url, error)
                if not self._speaker_model_available():
                    raise SpeakerModelUnavailable(
                        f"Remote speaker embedding unavailable ({error}) and no local model at {self.speaker_model}"
                    ) from error
        return self._embed_local(pcm), {"source": "local"}

    def embed(self, request: dict) -> dict:
        audio_path = request.get("audio_path")
        if not audio_path:
            raise ValueError("audio_path is required")
        pcm = decode_pcm(str(audio_path))
        start_sec = request.get("start_sec")
        end_sec = request.get("end_sec")
        if start_sec is not None and end_sec is not None and float(end_sec) > float(start_sec):
            pcm = slice_pcm(pcm, float(start_sec), float(end_sec))
        max_samples = 60 * SAMPLE_RATE
        if len(samples_of(pcm)) > max_samples:
            pcm = pcm[: max_samples * 2]
        full_duration = len(samples_of(pcm)) / SAMPLE_RATE
        apply_vad = bool(request.get("apply_vad", True))
        min_seconds = float(request.get("min_seconds", 1.6))
        clean_pcm, clean_sec = pcm, full_duration
        if apply_vad:
            try:
                candidate, _ = clean_speech_pcm(pcm)
                candidate_sec = len(samples_of(candidate)) / SAMPLE_RATE
                if candidate_sec >= min_seconds:
                    clean_pcm, clean_sec = candidate, candidate_sec
                elif full_duration < min_seconds:
                    raise ValueError(
                        f"Audio too short: {candidate_sec:.2f}s clean, {full_duration:.2f}s total (need {min_seconds:.2f}s)"
                    )
            except ValueError:
                raise
            except Exception as error:  # noqa: BLE001 - VAD failure must degrade, not fail the request
                logging.warning("Voiceprint VAD failed, using full clip: %s", error)
        elif full_duration < min_seconds:
            raise ValueError(f"Audio too short: {full_duration:.2f}s (need {min_seconds:.2f}s)")

        started = time.perf_counter()
        embed_meta: list[dict] = []
        with self._embed_lock:
            if clean_sec > 9.0:
                values = samples_of(clean_pcm)
                window_samples = 6 * SAMPLE_RATE
                positions = [
                    0,
                    max(0, (len(values) - window_samples) // 2),
                    max(0, len(values) - window_samples),
                ]
                accumulator = [0.0] * EMBEDDING_DIM
                for position in positions:
                    window_pcm = clean_pcm[position * 2 : (position + window_samples) * 2]
                    vector, meta = self._embed_vector(window_pcm)
                    embed_meta.append(meta)
                    accumulator = [left + right for left, right in zip(accumulator, vector)]
                embedding = l2_normalize(accumulator)
                bucket_frames = 600
            else:
                embedding, meta = self._embed_vector(clean_pcm)
                embed_meta.append(meta)
                bucket_frames = 200 if clean_sec < 3.0 else 400 if clean_sec < 5.0 else 600
        latency_ms = (time.perf_counter() - started) * 1000.0
        stats = detect_speech(clean_pcm)
        remote_ms = [float(meta["remote_ms"]) for meta in embed_meta if meta.get("remote_ms") is not None]
        source = ",".join(sorted({str(meta.get("source")) for meta in embed_meta}))
        logging.info(
            "embed: dim=%d clean_seconds=%.3f total_ms=%.2f source=%s remote_ms=%s",
            len(embedding), clean_sec, latency_ms, source,
            round(sum(remote_ms), 2) if remote_ms else "-",
        )
        return {
            "embedding": embedding,
            "clean_seconds": round(clean_sec, 3),
            "snr_db": round(float(stats["snr_db"]), 2),
            "rms_db": round(overall_rms_db(clean_pcm), 2),
            "bucket_frames": bucket_frames,
            "latency_ms": round(latency_ms, 2),
        }

    def health(self) -> dict:
        model_available = self._speaker_model_available()
        remote_configured = bool(self.embed_url)
        return {
            "models_root": "buzzasr+energy-vad",
            "silero_available": True,
            "moss_available": True,
            "redimnet_available": model_available or remote_configured,
            "audio_set_available": False,
            "sound_analysis_available": False,
            "silero_loaded": True,
            "moss_loaded": True,
            "redimnet_loaded": self._extractor is not None or remote_configured,
            "audio_set_loaded": False,
            "moss_accelerator_mask": 0,
            "redimnet_accelerator_mask": 0,
            "idle_eviction_seconds": 0,
            "last_used_unix": self.last_used,
            "thermal_state": "nominal",
            "engine": "buzzasr+energy-vad",
            "buzz_url": self.buzz.url,
            "speaker_model": self.speaker_model,
            "speaker_model_available": model_available,
            "embed_url": self.embed_url,
            "embed_mode": "remote" if remote_configured else "local",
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
                    self.send_json(200, bridge.embed(request))
                elif path == "/internal/v1/unload":
                    self.send_json(200, {"ok": True})
                else:
                    self.fail(404, "not_found", f"Unknown route: POST {path}")
            except urllib.error.HTTPError as error:
                self.fail(503, "speech_unavailable", f"BuzzASR HTTP {error.code}")
            except SpeakerModelUnavailable as error:
                self.fail(503, "speaker_unavailable", str(error))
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
    parser.add_argument("--speaker-model", default=os.environ.get("MOMO_SPEAKER_MODEL"))
    parser.add_argument("--speaker-threads", type=int, default=int(os.environ.get("MOMO_SPEAKER_THREADS", "2")))
    parser.add_argument(
        "--embed-url",
        default=os.environ.get("MOMO_EMBED_URL", "http://10.8.1.70:12302/embed"),
        help="Remote speaker embedding endpoint (empty string forces local inference)",
    )
    parser.add_argument("--embed-token", default=os.environ.get("MOMO_EMBED_TOKEN", ""))
    parser.add_argument("--embed-timeout", type=float, default=float(os.environ.get("MOMO_EMBED_TIMEOUT", "30")))
    parser.add_argument("--selftest", action="store_true", help="Check ffmpeg/BuzzASR/speaker model and exit")
    args = parser.parse_args()
    data_dir = args.data_dir or (Path.home() / "workspace/momo-data")
    speaker_model = args.speaker_model or str(
        data_dir / "runtime/linux-port/models" / DEFAULT_SPEAKER_MODEL
    )

    if args.selftest:
        probe = pcm_wav(bytes(FRAME_SAMPLES * 2 * 2))
        result = BuzzClient(args.buzz_url, timeout=15).transcribe(probe)
        speaker = {"model": speaker_model, "exists": Path(speaker_model).is_file()}
        try:
            extractor = create_speaker_extractor(speaker_model, args.speaker_threads)
            speaker["dim"] = int(extractor.dim)
        except Exception as error:  # noqa: BLE001 - report the reason in the selftest JSON
            speaker["error"] = str(error)
        print(json.dumps({"ffmpeg": subprocess.run(["ffmpeg", "-version"], capture_output=True).returncode == 0,
                          "buzz_ok": isinstance(result, dict), "buzz_url": args.buzz_url,
                          "speaker": speaker, "embed_url": args.embed_url}, ensure_ascii=False))
        return 0

    token = args.token
    if not token and args.data_dir:
        token = (args.data_dir / "api-key").read_text(encoding="utf-8").strip()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    server = ThreadingHTTPServer(
        (args.host, args.port),
        handler_class(Bridge(
            token,
            args.buzz_url,
            speaker_model=speaker_model,
            speaker_threads=args.speaker_threads,
            embed_url=args.embed_url,
            embed_token=args.embed_token or token,
            embed_timeout=args.embed_timeout,
        )),
    )
    server.daemon_threads = True
    logging.info(
        "Linux speech bridge (BuzzASR) listening on %s:%d, buzz=%s, speaker_model=%s, embed_url=%s",
        args.host, args.port, args.buzz_url, speaker_model, args.embed_url or "(local)",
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
