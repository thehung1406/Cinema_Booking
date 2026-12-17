"""Ghép các clip demo thành 2 video: không tiếng và lồng tiếng (VieNeu-TTS).

    tmp/vieneu-venv/Scripts/python apps/web/demo/dub/build_video.py [--no-speedup]

Đầu vào:
  tmp/demo-video/clips/*.webm + timeline.json   (từ npm run demo:record)
  tmp/demo-video/tts/*.wav + manifest.json       (từ dub/tts.py)
  Cảnh 07 (tự quay hộp thư): thả file 07-*.mp4|webm|mov|mkv vào clips/, script tự ghép.

Mỗi câu thoại bắt đầu đúng tại mốc của nó trong clip. Nếu câu trước đọc chưa xong khi
tới mốc kế tiếp, hình được giữ (freeze) ở khung ngay trước mốc đó cho tới khi đọc xong,
nên tiếng luôn khớp hình. Khoảng im lặng dài (chờ AI, chờ chuyển trang) được tua nhanh
tối đa 2.5 lần (tắt bằng --no-speedup). Hai video dùng chung một hình, chỉ khác có/không có tiếng.

Đầu ra (tmp/demo-video/):
  Cinema-Booking-demo-khong-tieng.mp4
  Cinema-Booking-demo-long-tieng.mp4
  Cinema-Booking-demo.srt              (phụ đề theo lời thoại)
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
import numpy as np
import soundfile as sf

DEMO = Path(__file__).resolve().parents[1]
REPO = DEMO.parents[2]
ROOT = REPO / "tmp" / "demo-video"
CLIPS = ROOT / "clips"
TTS = ROOT / "tts"
BUILD = ROOT / "build"
FF = imageio_ffmpeg.get_ffmpeg_exe()

SR = 48000
FPS = 25
GAP = 0.35  # nghỉ tối thiểu giữa hai câu
LEAD = 0.6  # câu đầu cảnh bắt đầu sớm nhất tại đây
TAIL = 1.0  # giữ hình sau câu cuối
FADE = 0.4
# Tua nhanh khoảng im lặng: chừa IDLE_AFTER giây sau câu và IDLE_BEFORE giây trước mốc kế,
# phần ở giữa (nếu dài >= IDLE_MIN) được tua về ~IDLE_TARGET giây, tối đa MAX_SPEED lần.
IDLE_AFTER = 1.5
IDLE_BEFORE = 1.0
IDLE_MIN = 3.0
IDLE_TARGET = 2.5
MAX_SPEED = 2.5
NAME = "Cinema-Booking-demo"


def ffmpeg(*args: str) -> None:
    cmd = [FF, "-hide_banner", "-loglevel", "error", "-y", *args]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        sys.exit(f"ffmpeg lỗi:\n{' '.join(cmd)}\n{res.stderr}")


def probe_duration(path: Path) -> float:
    res = subprocess.run([FF, "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", res.stderr)
    if not m:
        sys.exit(f"không đọc được thời lượng {path}")
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def load_line(file: Path) -> np.ndarray:
    audio, sr = sf.read(file, dtype="float32")
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    assert sr == SR, f"{file} sample rate {sr}"
    rms = float(np.sqrt(np.mean(audio**2))) or 1e-9
    audio = audio * (10 ** (-19 / 20) / rms)  # cân bằng âm lượng các câu
    peak = float(np.max(np.abs(audio))) or 1.0
    if peak > 0.95:
        audio = audio * (0.95 / peak)
    n = int(0.01 * SR)
    ramp = np.linspace(0, 1, n, dtype=np.float32)
    audio[:n] *= ramp
    audio[-n:] *= ramp[::-1]
    return audio


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def plan_scene(sid: str, scene_lines: list, manifest: dict, timeline: dict | None, clip: Path, speedup: bool):
    """Trả về (đoạn hình [(a, b, pre, post, speed)], câu thoại [(out_t, audio, text)], tổng thời lượng).

    a/b: khoảng trong clip gốc; pre/post: giây giữ hình (freeze) trước/sau đoạn; speed: hệ số tua.
    """
    if timeline:
        marks = {m["name"]: m["t"] for m in timeline["marks"]}
        start, end = marks.get("ready", 0.0), timeline["duration"]
    else:
        marks, start, end = {}, 0.0, probe_duration(clip)

    # Lượt 1: mỗi câu bắt đầu tại mốc; nếu câu trước chưa đọc xong thì giữ hình ở mốc.
    freezes: dict[float, float] = {}
    lines = []  # (t_src | None, t_out, audio, text)
    offset = 0.0
    cursor = LEAD - GAP
    for idx, line in enumerate(scene_lines):
        key = f"{sid}-{idx:02d}-{line['at']}"
        info = manifest.get(key)
        if not info:
            sys.exit(f"thiếu giọng đọc cho {key}: chạy dub/tts.py")
        audio = load_line(TTS / info["file"])
        t = marks.get(line["at"])
        if t is None:  # cảnh không có mốc (07): đọc nối tiếp
            t_src, t_out = None, max(cursor + GAP, LEAD)
        else:
            t_src = max(start, t)
            t_out = t_src - start + offset
            need = max(cursor + GAP, LEAD) - t_out
            if need > 0:
                freezes[t_src] = freezes.get(t_src, 0.0) + need
                offset += need
                t_out += need
        lines.append((t_src, t_out, audio, line["text"]))
        cursor = t_out + len(audio) / SR
    tail = max(0.0, cursor + TAIL - (end - start + offset))
    freezes[end] = freezes.get(end, 0.0) + tail

    # Lượt 2: tua nhanh các khoảng im lặng dài (chờ AI trả lời, chờ chuyển trang...).
    windows = []
    if speedup and all(src is not None for src, *_ in lines):
        for i, (src, _, audio, _) in enumerate(lines):
            nxt = lines[i + 1][0] if i + 1 < len(lines) else end
            a = src + len(audio) / SR + IDLE_AFTER
            b = nxt - (IDLE_BEFORE if i + 1 < len(lines) else TAIL)
            if b - a >= IDLE_MIN and not freezes.get(nxt if i + 1 < len(lines) else end):
                windows.append((a, b, min(MAX_SPEED, (b - a) / IDLE_TARGET)))

    cuts = sorted({start, end, *[t for t in freezes if start < t < end], *[x for w in windows for x in w[:2]]})
    segments = []
    for a, b in zip(cuts, cuts[1:]):
        speed = next((w[2] for w in windows if w[0] <= a and b <= w[1]), 1.0)
        segments.append((a, b, freezes.get(start, 0.0) if a == start else 0.0, freezes.get(b, 0.0), speed))

    def out_at(src: float) -> float:
        t = 0.0
        for a, b, pre, post, speed in segments:
            if b > src:  # mốc nằm trong đoạn này (freeze tại mốc là post của đoạn trước)
                return t + pre + (src - a) / speed
            t += pre + (b - a) / speed + post
        return t

    placed = [((out_at(src) if src is not None else t_out), audio, text) for src, t_out, audio, text in lines]
    total = sum(pre + (b - a) / speed + post for a, b, pre, post, speed in segments)
    return segments, placed, total


def render_scene(sid: str, clip: Path, segments: list, total: float) -> Path:
    out = BUILD / f"scene-{sid}.mp4"
    n = len(segments)
    parts = [f"[0:v]split={n}" + "".join(f"[i{k}]" for k in range(n))]
    for k, (a, b, pre, post, speed) in enumerate(segments):
        pts = "(PTS-STARTPTS)" + (f"/{speed:.4f}" if speed > 1.001 else "")
        pad = f",tpad=stop_mode=clone:stop_duration={post:.3f}" if post > 0.001 else ""
        if pre > 0.001:
            pad += f",tpad=start_mode=clone:start_duration={pre:.3f}"
        parts.append(f"[i{k}]trim=start={a:.3f}:end={b:.3f},setpts={pts}{pad}[s{k}]")
    parts.append(
        "".join(f"[s{k}]" for k in range(n))
        + f"concat=n={n}:v=1:a=0,fps={FPS},"
        + "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,"
        + f"format=yuv420p,fade=t=in:st=0:d={FADE},fade=t=out:st={max(0, total - FADE):.3f}:d={FADE}[v]"
    )
    ffmpeg(
        "-i", str(clip), "-filter_complex", ";".join(parts), "-map", "[v]", "-an",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-r", str(FPS),
        "-movflags", "+faststart", str(out),
    )
    return out


SPEEDUP = "--no-speedup" not in sys.argv


def publish(tmp: Path, final: Path) -> Path:
    """Thay file đích; nếu nó đang mở trong trình phát (Windows khóa file) thì lưu tên khác."""
    try:
        tmp.replace(final)
        return final
    except PermissionError:
        alt = final.with_name(f"{final.stem}-moi{final.suffix}")
        tmp.replace(alt)
        print(f"! {final.name} đang được mở ở chương trình khác, đã lưu bản mới thành {alt.name}")
        return alt


def main() -> int:
    BUILD.mkdir(parents=True, exist_ok=True)
    narration = json.loads((DEMO / "narration.json").read_text(encoding="utf-8"))
    timeline = json.loads((CLIPS / "timeline.json").read_text(encoding="utf-8"))["scenes"]
    manifest = json.loads((TTS / "manifest.json").read_text(encoding="utf-8"))

    videos, tracks, subs = [], [], []
    clock = 0.0
    for sid in sorted(narration["scenes"]):
        tl = timeline.get(sid)
        if tl:
            clip = CLIPS / tl["file"]
        else:
            found = sorted(p for p in CLIPS.glob(f"{sid}-*") if p.suffix.lower() in {".mp4", ".webm", ".mov", ".mkv"})
            if not found:
                print(f"{sid}: chưa có clip, bỏ qua (giọng đọc: tmp/demo-video/tts/{sid}-*.wav)")
                continue
            clip = found[0]
        segments, placed, total = plan_scene(sid, narration["scenes"][sid]["lines"], manifest, tl, clip, SPEEDUP)
        video = render_scene(sid, clip, segments, total)
        real = probe_duration(video)
        track = np.zeros(int(round(real * SR)), dtype=np.float32)
        for t_out, audio, text in placed:
            i = int(round(t_out * SR))
            seg = audio[: max(0, len(track) - i)]
            track[i : i + len(seg)] += seg
            subs.append((clock + t_out, clock + t_out + len(audio) / SR, text))
        frozen = sum(pre + post for _, _, pre, post, _ in segments)
        saved = sum((b - a) * (1 - 1 / s) for a, b, _, _, s in segments)
        print(f"{sid}: {real:6.1f}s (giữ hình +{frozen:4.1f}s, tua nhanh -{saved:4.1f}s) — {clip.name}")
        videos.append(video)
        tracks.append(track)
        clock += real

    listing = BUILD / "concat.txt"
    listing.write_text("".join(f"file '{v.as_posix()}'\n" for v in videos), encoding="utf-8")
    silent = BUILD / "silent.mp4"
    ffmpeg("-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(silent))

    voice = BUILD / "narration.wav"
    sf.write(voice, np.clip(np.concatenate(tracks), -1, 1), SR)
    dubbed = BUILD / "dubbed.mp4"
    ffmpeg(
        "-i", str(silent), "-i", str(voice), "-map", "0:v", "-map", "1:a",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR), "-ac", "2",
        "-movflags", "+faststart", str(dubbed),
    )

    silent = publish(silent, ROOT / f"{NAME}-khong-tieng.mp4")
    dubbed = publish(dubbed, ROOT / f"{NAME}-long-tieng.mp4")
    srt = ROOT / f"{NAME}.srt"
    srt.write_text(
        "\n".join(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{text}\n" for i, (a, b, text) in enumerate(subs, 1)),
        encoding="utf-8",
    )
    print(f"\ntổng: {clock / 60:.2f} phút")
    for p in (silent, dubbed, srt):
        print(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
