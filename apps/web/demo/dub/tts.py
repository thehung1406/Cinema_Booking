"""Sinh giọng đọc cho từng câu trong demo/narration.json bằng VieNeu-TTS (v3 Turbo).

Chạy bằng venv có cài vieneu:
    tmp/vieneu-venv/Scripts/python apps/web/demo/dub/tts.py [--voice "Hải Đăng"] [--force]

Giọng v4 trên VieNeu Cloud (ví dụ "Nhật Phong", id nhat-phong) chỉ có qua API:
    tmp/vieneu-venv/Scripts/python apps/web/demo/dub/tts.py --api --voice nhat-phong
API key lấy từ biến môi trường VIENEU_API_KEY hoặc dòng VIENEU_API_KEY=... trong demo/.env.demo (gitignored).

Đầu ra: tmp/demo-video/tts/<scene>-<idx>-<mark>.wav + manifest.json (thời lượng từng câu).
Câu đã sinh (cùng text + voice) được giữ lại, chỉ sinh câu mới/đổi.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import io
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import soundfile as sf

DEMO = Path(__file__).resolve().parents[1]
REPO = DEMO.parents[2]
OUT = REPO / "tmp" / "demo-video" / "tts"

# Viết lại để model đọc đúng thuật ngữ (đã kiểm tra bằng phonemizer sea-g2p).
SPOKEN = [
    (r"HMAC-SHA512", "HMAC SHA 512"),
    (r"\bBM25\b", "BM 25"),
    (r"\bRabbitMQ\b", "Rabbit em kiu"),
    (r"\bOTP\b", "ô tê pê"),
    (r"\bAI\b", "ây ai"),
]


def spoken(text: str) -> str:
    for pat, rep in SPOKEN:
        text = re.sub(pat, rep, text)
    return text


API_URL = "https://api.vieneu.io/api/v1/audio/speech"


def api_key() -> str:
    key = os.environ.get("VIENEU_API_KEY", "")
    env = DEMO / ".env.demo"
    if not key and env.exists():
        for raw in env.read_text(encoding="utf-8").splitlines():
            if raw.strip().startswith("VIENEU_API_KEY="):
                key = raw.split("=", 1)[1].strip().strip('"')
    if not key:
        sys.exit("thiếu VIENEU_API_KEY (biến môi trường hoặc apps/web/demo/.env.demo)")
    return key


class CloudTTS:
    """VieNeu v4 Cloud API (OpenAI-compatible /audio/speech), trả WAV 48 kHz."""

    def __init__(self) -> None:
        self.key = api_key()

    def infer(self, text: str, voice: str) -> np.ndarray:
        body = json.dumps(
            {"model": "vieneu-v4", "input": text, "voice": voice, "response_format": "wav", "sample_rate": 48000}
        ).encode()
        req = urllib.request.Request(
            API_URL, data=body, method="POST",
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
        )
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=180) as res:
                    audio, sr = sf.read(io.BytesIO(res.read()), dtype="float32")
                break
            except urllib.error.HTTPError as err:
                detail = err.read().decode("utf-8", "replace")[:300]
                if err.code in (429, 500, 502, 503, 504) and attempt < 3:
                    time.sleep(5 * (attempt + 1))
                    continue
                sys.exit(f"VieNeu API lỗi {err.code}: {detail}")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if sr != 48000:
            import soxr

            audio = soxr.resample(audio, sr, 48000)
        return audio


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", default="Hải Đăng")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--scene", help="chỉ sinh cảnh này, ví dụ 08")
    ap.add_argument("--api", action="store_true", help="dùng VieNeu v4 Cloud API thay vì model local")
    args = ap.parse_args()

    narration = json.loads((DEMO / "narration.json").read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    manifest = {k: v for k, v in manifest.items() if k != "_meta"}

    if args.api:
        tts = CloudTTS()
    else:
        from vieneu import Vieneu

        tts = Vieneu()
    sr = 48000
    started = time.time()
    produced = 0
    for sid, scene in sorted(narration["scenes"].items()):
        if args.scene and sid != args.scene:
            continue
        for idx, line in enumerate(scene["lines"]):
            text = spoken(line["text"])
            key = f"{sid}-{idx:02d}-{line['at']}"
            digest = hashlib.sha1(f"{args.voice}|{text}".encode()).hexdigest()[:12]
            wav = OUT / f"{key}.wav"
            prev = manifest.get(key)
            if not args.force and prev and prev.get("digest") == digest and wav.exists():
                continue
            t0 = time.time()
            audio = np.asarray(tts.infer(text, voice=args.voice), dtype=np.float32)
            sf.write(wav, audio, sr)
            dur = len(audio) / sr
            manifest[key] = {
                "scene": sid,
                "index": idx,
                "at": line["at"],
                "file": wav.name,
                "seconds": round(dur, 3),
                "digest": digest,
                "voice": args.voice,
                "text": line["text"],
                "spoken": text,
            }
            produced += 1
            print(f"{key}: {dur:5.1f}s audio in {time.time() - t0:5.1f}s", flush=True)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    total = sum(v["seconds"] for v in manifest.values())
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"done: {produced} new lines, {total / 60:.1f} min of speech, {time.time() - started:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
