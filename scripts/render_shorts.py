#!/usr/bin/env python3
"""쇼츠 초안 MP4 렌더 (ffmpeg + PIL).

`youtube-drafts/{date}/shorts-info/draft.json`을 읽어
  ① 1080×1920 스틸 카드(장면별 색·문구) → ② 컷별 줌(켄번즈) 클립 → ③ 자막(ASS) 번인
  → ④ BGM(합성 플레이스홀더) + 음성(무료 edge-tts, 선택) 믹스 → `shorts.mp4`

음성이 없으면 장면을 2초 고정 컷으로 만들고, edge-tts 음성이 있으면 장면마다 실제 음성 길이에
맞춰 컷 길이·자막 시각을 다시 계산한다. TTS는 실패해도 전체를 실패시키지 않는다(음성 없이 렌더).

사용법
  python3 scripts/render_shorts.py                       # 음성 시도(edge-tts) 후 렌더
  python3 scripts/render_shorts.py --no-tts              # 음성 없이 2초 컷
  python3 scripts/render_shorts.py --date 2026-11-26 --voice ko-KR-SunHiNeural
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yt_common as Y  # noqa: E402

W, H = 1080, 1920
FPS = 30
HOOK_SECONDS = 1.5
MIN_SCENE_SECONDS = 1.7
SCENE_PAD_SECONDS = 0.15
DEFAULT_VOICE = "ko-KR-HyunsuMultilingualNeural"
DEFAULT_RATE = "auto"          # 대본 분량에 맞춰 속도를 계산한다(4.4자/초 = +0%)
BASE_CHARS_PER_SEC = 3.9
FONT_DIR = Y.ROOT / "assets" / "fonts"
# 저장소에 폰트를 하나 커밋해 두어 CI·로컬 결과가 같게 만든다(공백 글리프가 없는 폰트는 쓰지 않는다).
FONT_BOLD_CANDIDATES = [
    FONT_DIR / "NotoSansKR-Medium.otf",
    Path("/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Bold.otf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    Path("/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf"),
]
FONT_REG_CANDIDATES = [
    FONT_DIR / "NotoSansKR-Medium.otf",
    Path("/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
]

# 장면별 색: (위, 아래, 강조). 다크 톤 + 노란/청록 강조로 자막 대비를 확보한다.
PALETTES = [
    ("#0D1B2A", "#1B3A54", "#FFD24A"),
    ("#1A1024", "#3B2350", "#FFC94B"),
    ("#0A2A24", "#13463A", "#F4D24C"),
    ("#2B1A15", "#4D2E22", "#FFD36E"),
    ("#101820", "#22333F", "#57D9C9"),
    ("#201B2E", "#37305A", "#FFD24A"),
]


def ffmpeg_bin() -> str:
    for cand in [os.environ.get("FFMPEG_PATH", ""), shutil.which("ffmpeg") or "",
                 "/usr/local/lib/python3.12/site-packages/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2"]:
        if cand and Path(cand).exists():
            return cand
    raise RuntimeError("ffmpeg 를 찾을 수 없습니다(FFMPEG_PATH 로 지정 가능).")


def run(cmd: list[str], quiet: bool = True) -> None:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"명령 실패({p.returncode}): {' '.join(cmd[:6])}…\n{p.stderr[-1500:]}")


def probe_duration(path: Path) -> float:
    p = subprocess.run([ffmpeg_bin(), "-hide_banner", "-i", str(path)], capture_output=True, text=True)
    for line in p.stderr.splitlines():
        if "Duration:" in line:
            t = line.split("Duration:")[1].split(",")[0].strip()
            h, m, s = t.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
    return 0.0


# ---------------------------------------------------------------- 스틸 카드
def hex_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def pick_font(cands: list[Path]) -> Path:
    for c in cands:
        if c.exists():
            return c
    raise RuntimeError("한글 폰트를 찾을 수 없습니다. assets/fonts/NanumSquareB.ttf 를 확인하세요.")


def load_fonts():
    from PIL import ImageFont
    bold = pick_font(FONT_BOLD_CANDIDATES)
    reg = pick_font(FONT_REG_CANDIDATES) if any(p.exists() for p in FONT_REG_CANDIDATES) else bold
    return (lambda size: ImageFont.truetype(str(bold), size),
            lambda size: ImageFont.truetype(str(reg), size))


def wrap_text(draw, text: str, font, max_width: int) -> list[str]:
    lines, cur = [], ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=font) <= max_width or not cur:
            cur = trial
        else:
            lines.append(cur.strip())
            cur = ch
    if cur.strip():
        lines.append(cur.strip())
    return lines


def balanced_wrap(draw, text: str, font, max_width: int, max_lines: int) -> list[str] | None:
    """띄어쓰기 단위로 끊되 줄 길이를 고르게 나눈다(마지막 줄에 한 글자만 남는 것 방지)."""
    words = text.split()
    if not words:
        return []
    if len(words) == 1:
        return [words[0]]
    best = None
    import itertools
    for k in range(1, min(max_lines, len(words)) + 1):
        for cuts in itertools.combinations(range(1, len(words)), k - 1):
            idx = (0,) + cuts + (len(words),)
            lines = [" ".join(words[idx[i]:idx[i + 1]]) for i in range(len(idx) - 1)]
            widths = [draw.textlength(ln, font=font) for ln in lines]
            if max(widths) > max_width:
                continue
            score = max(widths) + (max_width * 0.04 * k)  # 줄 수가 적고 폭이 고른 쪽
            if best is None or score < best[0]:
                best = (score, lines)
        if best:
            break
    return best[1] if best else None


def best_fit(draw, text: str, font_fn, max_width: int, max_lines: int,
             start: int, floor: int = 54):
    size = start
    while size >= floor:
        font = font_fn(size)
        lines = balanced_wrap(draw, text, font, max_width, max_lines)
        if lines:
            return font, lines, size
        size -= 6
    font = font_fn(floor)
    return font, wrap_text(draw, text, font, max_width)[:max_lines], floor


def make_still(path: Path, text: str, sub: str, idx_label: str, chip: str,
               palette: tuple[str, str, str], fonts, is_hook: bool = False) -> None:
    from PIL import Image, ImageDraw, ImageFilter
    bold, reg = fonts
    top, bottom, accent = (hex_rgb(c) for c in palette)
    img = Image.new("RGB", (W, H), top)
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    # 부드러운 빛 번짐
    glow = Image.new("RGB", (W, H), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([W * 0.15, H * 0.12, W * 0.95, H * 0.55], fill=tuple(int(c * 0.55) for c in bottom))
    glow = glow.filter(ImageFilter.GaussianBlur(180))
    img = Image.blend(img, Image.composite(glow, img, glow.convert("L")), 0.55)
    d = ImageDraw.Draw(img, "RGBA")
    # 대각선 밴드
    d.polygon([(0, H * 0.30), (W, H * 0.18), (W, H * 0.40), (0, H * 0.52)], fill=(255, 255, 255, 8))
    # 하단 그라데이션(자막 가독성)
    for y in range(int(H * 0.60), H):
        a = int(190 * ((y - H * 0.60) / (H * 0.40)) ** 1.2)
        d.line([(0, y), (W, y)], fill=(4, 6, 8, a))
    # 상단 칩
    chip_font = bold(38)
    tw = d.textlength(chip, font=chip_font)
    d.rounded_rectangle([60, 92, 60 + tw + 56, 168], radius=38, fill=(accent[0], accent[1], accent[2], 235))
    d.text((88, 112), chip, font=chip_font, fill=tuple(int(c * 0.15) for c in top))
    # 컷 번호
    d.text((W - 60 - d.textlength(idx_label, font=reg(34)), 112), idx_label, font=reg(34),
           fill=(255, 255, 255, 165))
    # 본문 배치(블록 전체를 화면 세로 42% 지점에 가운데 정렬)
    max_w = W - 144
    start_size = 128 if is_hook else 108
    font, lines, size = best_fit(d, text, bold, max_w, 3, start_size, floor=62 if is_hook else 56)
    line_h = int(size * 1.24)
    block_h = 14 + 62 + line_h * len(lines) + (108 if sub else 0)
    bar_y = max(240, int(H * 0.42 - block_h / 2))
    bar_w = 132 if not is_hook else 168
    d.rounded_rectangle([72, bar_y, 72 + bar_w, bar_y + 14], radius=7, fill=accent + (255,))
    y = bar_y + 62
    for ln in lines:
        d.text((72, y), ln, font=font, fill=(255, 255, 255), stroke_width=3, stroke_fill=(0, 0, 0, 130))
        y += line_h
    if sub:
        sub_font = reg(54)
        sy = y + 26
        for ln in wrap_text(d, sub, sub_font, max_w)[:2]:
            d.text((74, sy), ln, font=sub_font, fill=(255, 255, 255, 225), stroke_width=2,
                   stroke_fill=(0, 0, 0, 140))
            sy += 68
    img.save(path, quality=92)


# ---------------------------------------------------------------- 음성
def tts_scene(text: str, out_mp3: Path, voice: str, rate: str) -> bool:
    cmd = [sys.executable, "-m", "edge_tts", "--voice", voice, f"--rate={rate}",
           "--text", text, "--write-media", str(out_mp3)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return False
    return p.returncode == 0 and out_mp3.exists() and out_mp3.stat().st_size > 1000


def normalize_audio(src: Path, dst: Path) -> float:
    """앞뒤 무음을 잘라 장면 길이가 늘어지지 않게 한다. 잘린 길이(초)를 돌려준다."""
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-af",
         "silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,"
         "areverse,silenceremove=start_periods=1:start_silence=0.08:start_threshold=-45dB,areverse",
         "-ar", "44100", "-ac", "2", str(dst)])
    return probe_duration(dst)


def voice_rate(scenes: list[dict], override: str = "") -> str:
    if override and override != "auto":
        return override
    chars = sum(Y.count_chars_no_space(s.get("narration", "")) for s in scenes) or 1
    target = min(54.0, max(46.0, chars / 5.0))         # 목표 영상 길이(초)
    overhead = HOOK_SECONDS + len(scenes) * SCENE_PAD_SECONDS
    pct = round((chars / max(10.0, target - overhead) / BASE_CHARS_PER_SEC - 1) * 100)
    return f"+{max(0, min(40, pct))}%"


def make_voice_tracks(scenes: list[dict], voice_dir: Path, voice: str, rate: str) -> tuple[list[float], str] | None:
    Y.ensure_dir(voice_dir)
    durations: list[float] = []
    for i, sc in enumerate(scenes, 1):
        text = (sc.get("narration") or "").strip()
        mp3 = voice_dir / f"s{i:02d}.mp3"
        wav = voice_dir / f"s{i:02d}.wav"
        if not text:
            durations.append(0.0)
            continue
        ok = tts_scene(text, mp3, voice, rate) or tts_scene(text, mp3, voice, rate)
        if not ok:
            print(f"  ! TTS 실패({i}번 장면) — 음성 없이 렌더합니다.", file=sys.stderr)
            return None
        durations.append(normalize_audio(mp3, wav))
    return durations, rate


# ---------------------------------------------------------------- BGM
def make_bgm(path: Path, seconds: float) -> None:
    """합성 앰비언트 베드(A2·E3·A3 오픈 코드). 실제 발행 때 채널 BGM으로 교체하는 플레이스홀더."""
    fade_out = max(0.0, seconds - 3.5)
    graph = (
        "sine=frequency=110:sample_rate=44100:duration=%.2f[a0];"
        "sine=frequency=164.81:sample_rate=44100:duration=%.2f[a1];"
        "sine=frequency=220:sample_rate=44100:duration=%.2f[a2];"
        "[a0]volume=0.30[x0];[a1]volume=0.20[x1];[a2]volume=0.10[x2];"
        "[x0][x1][x2]amix=inputs=3:duration=longest:normalize=0,tremolo=f=0.10:d=0.40,volume=0.6,"
        "afade=t=in:st=0:d=1.5,afade=t=out:st=%.2f:d=3.0[out]"
    ) % (seconds, seconds, seconds, fade_out)
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
         "-filter_complex", graph, "-map", "[out]", "-c:a", "pcm_s16le", str(path)])


# ---------------------------------------------------------------- 클립
def zoom_filter(idx: int, frames: int) -> str:
    dur = max(1, frames)
    if idx % 3 == 1:
        z = f"min(1.0+0.09*on/{dur},1.10)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    elif idx % 3 == 2:
        z = f"max(1.10-0.09*on/{dur},1.0)"
        x, y = "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"
    else:
        z = "1.06"
        x, y = f"(iw-iw/zoom)*on/{dur}", "ih/2-(ih/zoom/2)"
    return (f"scale={int(W*1.5)}:{int(H*1.5)}:force_original_aspect_ratio=increase,"
            f"crop={int(W*1.5)}:{int(H*1.5)},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={W}x{H}:fps={FPS}")


def build_clip(still: Path, dur: float, audio: Path | None, out: Path, idx: int) -> None:
    frames = max(2, int(round(dur * FPS)))
    vf = zoom_filter(idx, frames) + ",format=yuv420p"
    cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-loop", "1", "-i", str(still)]
    if audio and audio.exists():
        cmd += ["-i", str(audio),
                "-af", f"adelay={int(0.12*1000)}|{int(0.12*1000)},apad,atrim=0:{dur:.3f},asetpts=N/SR/TB"]
    else:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo"]
    cmd += ["-vf", vf, "-t", f"{dur:.3f}", "-r", str(FPS),
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2", str(out)]
    run(cmd)


def render(date: str, out_dir: Path, use_tts: bool, voice: str, rate: str) -> dict:
    draft_path = out_dir / "draft.json"
    draft = Y.read_json(draft_path)
    if not draft:
        raise RuntimeError(f"{draft_path} 없음 — generate_youtube_drafts.py 를 먼저 실행하세요.")
    scenes = draft.get("scenes") or []
    if not scenes:
        raise RuntimeError("draft.json 에 scenes 가 없습니다.")
    build = Y.ensure_dir(out_dir / "build")
    stills = Y.ensure_dir(build / "stills")
    clips = Y.ensure_dir(build / "clips")
    fonts = load_fonts()
    chip = ((draft.get("hashtags") or ["정보"])[0] or "#정보").lstrip("#")

    # ① 음성 (선택)
    voice_durs: list[float] | None = None
    rate_used = ""
    if use_tts:
        rate_used = voice_rate(scenes, rate)
        got = make_voice_tracks(scenes, build / "voice", voice, rate_used)
        if got:
            voice_durs, rate_used = got
            for _ in range(2):
                total_voice = HOOK_SECONDS + sum(max(MIN_SCENE_SECONDS, d + SCENE_PAD_SECONDS) for d in voice_durs)
                pct = int(rate_used.strip("+%"))
                if total_voice <= 57 or pct >= 45:
                    break
                bump = f"+{min(45, pct + 8)}%"
                print(f"  · 음성 {total_voice:.0f}초 — 속도 {rate_used}→{bump} 재합성", file=sys.stderr)
                shutil.rmtree(build / "voice", ignore_errors=True)
                got = make_voice_tracks(scenes, build / "voice", voice, bump)
                if not got:
                    break
                voice_durs, rate_used = got
        if voice_durs is None:
            print("  · TTS 불가 — 2초 고정 컷으로 렌더", file=sys.stderr)
    if voice_durs:
        durations = [max(MIN_SCENE_SECONDS, d + SCENE_PAD_SECONDS) for d in voice_durs]
        timing_mode = "edge-tts"
    else:
        durations = [2.0] * len(scenes)
        timing_mode = "2s-grid"
        voice_durs = [0.0] * len(scenes)

    # ② 스틸
    total_scenes = len(scenes)
    hook_still = stills / "hook.jpg"
    make_still(hook_still, draft.get("hook_card", ""), draft.get("hook_sub", ""), "결론",
               chip, PALETTES[0], fonts, is_hook=True)
    for i, sc in enumerate(scenes):
        make_still(stills / f"s{i+1:02d}.jpg", sc.get("card") or sc.get("narration", ""), "",
                   f"{i+1}/{total_scenes}", chip, PALETTES[(i + 1) % len(PALETTES)], fonts)

    # ③ 클립
    build_clip(hook_still, HOOK_SECONDS, None, clips / "c000.mp4", 0)
    for i, sc in enumerate(scenes):
        audio = (build / "voice" / f"s{i+1:02d}.wav") if timing_mode == "edge-tts" else None
        build_clip(stills / f"s{i+1:02d}.jpg", durations[i], audio, clips / f"c{i+1:03d}.mp4", i + 1)
    concat_list = clips / "list.txt"
    concat_list.write_text("".join(f"file '{(clips / f'c{i:03d}.mp4').resolve()}'\n"
                                   for i in range(len(scenes) + 1)), encoding="utf-8")
    base = build / "base.mp4"
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", str(concat_list), "-c", "copy", str(base)])
    total = probe_duration(base)

    # ④ 자막(실제 길이로 다시 씀) + BGM + 믹스
    sub_path = out_dir / "subtitles.ass"
    Y.write_shorts_ass(sub_path, scenes, durations, offset=HOOK_SECONDS, chip="",
                       timing_note=("edge-tts 음성 길이에 맞춘 자막" if timing_mode == "edge-tts"
                                    else "2초 컷 기준 자막(음성 없음)"))
    bgm = build / "bgm.wav"
    make_bgm(bgm, total + 0.5)
    final = out_dir / "shorts.mp4"
    fc = (f"[0:v]ass={sub_path}:fontsdir={FONT_DIR}[v];"
          f"[1:a]volume=0.13[b];[0:a][b]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]")
    run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-i", str(base), "-i", str(bgm),
         "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-movflags", "+faststart",
         "-t", f"{total:.3f}", str(final)])

    # 정리: 클립은 지운다(스틸은 남겨 컷 디자인 확인용)
    shutil.rmtree(clips, ignore_errors=True)
    shutil.rmtree(build / "voice", ignore_errors=True)

    meta = {
        "date": date,
        "rendered_at": Y.kst_now().isoformat(timespec="seconds"),
        "timing_mode": timing_mode,
        "voice": voice if timing_mode == "edge-tts" else "",
        "voice_rate": rate_used if timing_mode == "edge-tts" else "",
        "scenes": len(scenes),
        "total_seconds": round(total, 2),
        "hook_seconds": HOOK_SECONDS,
        "scene_seconds": [round(d, 2) for d in durations],
        "mp4_bytes": final.stat().st_size if final.exists() else 0,
        "subtitle": "subtitles.ass",
        "stills": "build/stills/",
        "ffmpeg": ffmpeg_bin(),
    }
    Y.write_json(out_dir / "render-meta.json", meta)
    print(f"  ✓ {final} ({meta['total_seconds']}초, {meta['mp4_bytes']/1e6:.1f}MB, {timing_mode})",
          file=sys.stderr)
    return meta


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=os.environ.get("DRAFT_DATE") or Y.today_kst())
    ap.add_argument("--no-tts", action="store_true")
    ap.add_argument("--voice", default=os.environ.get("TTS_VOICE", DEFAULT_VOICE))
    ap.add_argument("--rate", default=os.environ.get("TTS_RATE", DEFAULT_RATE))
    args = ap.parse_args()
    out_dir = Y.YT_DIR / args.date / "shorts-info"
    try:
        render(args.date, out_dir, use_tts=not args.no_tts, voice=args.voice, rate=args.rate)
    except Exception as exc:  # noqa: BLE001
        print(f"::error::쇼츠 렌더 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
