"""Burned-in Shorts/Reels/TikTok-style subtitles, opening titles, watermark & CTA.

Renders crisp, anti-aliased TrueType captions directly onto cropped BGR frames via
Pillow + NumPy. Works on any ffmpeg build without requiring libass or freetype.

Supported subtitle styles (10):
  - casual        : Bold uppercase white text, thick outline, bright active word
  - default       : Clean white text with warm gold active word
  - pill          : Dark translucent rounded pill + colored active-word box
  - glow          : Neon highlight bar behind active word + bold crisp white text
  - kinetik       : Punchy extra-bold large kinetic text (fewer words per cue)
  - hormozi       : Viral Hormozi style — bold uppercase + bright green active pop + heavy 3D shadow
  - karaoke_box   : Bright white capsule card + dark ink + vibrant orange active-word pill
  - neon_magenta  : Electric pink/magenta neon glow + bold white uppercase
  - sinema        : Subtle cinematic soft-cream caption with gentle wide shadow
  - outline_tebal : High-impact yellow comic/poster text with extra-thick black stroke

Supported opening title styles (8, displayed for title_duration seconds, default 3s):
  - kutipan_terang : Bright white card with yellow quote badge & dark bold text
  - minimal        : Sleek dark card with warm yellow border & top accent bar
  - keramat        : Bold crimson/red card with dramatic white uppercase text
  - glitch         : White card with cyan & magenta chromatic offset shadows
  - breaking_news  : TV Breaking News badge header + dark bold news headline bar
  - kaca_blur      : Modern dark frosted-glass card with bright teal left accent bar
  - kuning_tegas   : Solid electric yellow poster card with bold black border & text
  - pita_gradien   : Deep ocean-to-teal cinema banner with warm gold accent border
"""
from bisect import bisect_right
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

FONT_CANDIDATES = (
    # macOS
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    "/System/Library/Fonts/Supplemental/Trebuchet MS Bold.ttf",
    "/System/Library/Fonts/HelveticaNeue.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
    # Linux
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
    # Windows
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
)

SIZE_SCALES = {
    "small": 0.85,
    "medium": 1.0,
    "large": 1.18,
}


def _hex_to_rgba(color: Optional[str], fallback: Tuple[int, int, int, int]) -> Tuple[int, int, int, int]:
    if not color or not isinstance(color, str):
        return fallback
    raw = color.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(c * 2 for c in raw)
    if len(raw) != 6:
        return fallback
    try:
        return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), 255)
    except ValueError:
        return fallback


def _load_bold_font(size: int):
    from PIL import ImageFont  # type: ignore

    for path in FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _format_srt_timestamp(seconds: float) -> str:
    total_ms = max(0, int(round(seconds * 1000)))
    ms = total_ms % 1000
    total_s = total_ms // 1000
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _extract_clip_words(
    segments: List[Dict],
    clip_start: float,
    clip_end: float,
) -> List[Dict]:
    """Return clip-relative word timings: [{word, start, end}, ...]."""
    clip_dur = max(0.0, clip_end - clip_start)
    words_out: List[Dict] = []

    for seg in segments:
        seg_start = float(seg.get("start", 0.0))
        seg_end = float(seg.get("end", 0.0))
        if seg_end <= clip_start or seg_start >= clip_end:
            continue

        raw_words = seg.get("words")
        if isinstance(raw_words, list) and raw_words:
            for w in raw_words:
                token = str(w.get("word", "")).strip()
                if not token:
                    continue
                ws = float(w.get("start", seg_start))
                we = float(w.get("end", seg_end))
                if we <= clip_start or ws >= clip_end:
                    continue
                rel_s = max(0.0, ws - clip_start)
                rel_e = min(clip_dur, max(rel_s + 0.08, we - clip_start))
                words_out.append({"word": token, "start": rel_s, "end": rel_e})
            continue

        text = str(seg.get("text", "")).strip()
        tokens = text.split()
        if not tokens:
            continue

        seg_dur = max(0.1, seg_end - seg_start)
        weights = [max(1, len(t.strip(".,!?;:\"'()[]"))) for t in tokens]
        total_w = float(sum(weights))
        cursor = seg_start

        for tok, weight in zip(tokens, weights):
            w_dur = seg_dur * (weight / total_w)
            ws = cursor
            we = cursor + w_dur
            cursor = we
            if we <= clip_start or ws >= clip_end:
                continue
            rel_s = max(0.0, ws - clip_start)
            rel_e = min(clip_dur, max(rel_s + 0.08, we - clip_start))
            words_out.append({"word": tok, "start": rel_s, "end": rel_e})

    words_out.sort(key=lambda item: item["start"])
    return words_out


def build_clip_subtitle_cues(
    segments: List[Dict],
    clip_start: float,
    clip_end: float,
    max_words_per_cue: int = 5,
    max_chars_per_cue: int = 34,
) -> List[Dict]:
    """Group clip words into punchy Shorts-friendly subtitle cues."""
    words = _extract_clip_words(segments, clip_start, clip_end)
    if not words:
        return []

    cues: List[Dict] = []
    buf: List[Dict] = []
    buf_chars = 0

    def _flush() -> None:
        nonlocal buf, buf_chars
        if not buf:
            return
        cues.append(
            {
                "start": buf[0]["start"],
                "end": buf[-1]["end"],
                "text": " ".join(w["word"] for w in buf),
                "words": list(buf),
            }
        )
        buf = []
        buf_chars = 0

    for w in words:
        word_text = w["word"]
        if buf:
            gap = w["start"] - buf[-1]["end"]
            projected_chars = buf_chars + 1 + len(word_text)
            if (
                gap > 0.55
                or len(buf) >= max_words_per_cue
                or projected_chars > max_chars_per_cue
            ):
                _flush()

        buf.append(w)
        buf_chars = len(word_text) if len(buf) == 1 else buf_chars + 1 + len(word_text)

        if word_text.endswith((".", "?", "!", ";")) and len(buf) >= 2:
            _flush()

    _flush()

    for i in range(len(cues) - 1):
        gap = cues[i + 1]["start"] - cues[i]["end"]
        if 0.0 < gap < 0.22:
            cues[i]["end"] = cues[i + 1]["start"]

    return cues


def write_clip_srt(cues: List[Dict], srt_path: str) -> str:
    """Write clip-relative cues to an .srt sidecar file."""
    lines: List[str] = []
    for idx, cue in enumerate(cues, start=1):
        lines.append(str(idx))
        lines.append(f"{_format_srt_timestamp(cue['start'])} --> {_format_srt_timestamp(cue['end'])}")
        lines.append(cue["text"])
        lines.append("")
    Path(srt_path).write_text("\n".join(lines), encoding="utf-8")
    return srt_path


class SubtitleOverlayRenderer:
    """Fast cached Pillow -> NumPy subtitle compositor supporting 10 Shorts styles."""

    def __init__(
        self,
        frame_w: int,
        frame_h: int,
        cues: List[Dict],
        style: str = "casual",
        highlight_color: Optional[str] = None,
        size: str = "medium",
        position: str = "bottom",
    ):
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.cues = cues
        self.style = (style or "casual").strip().lower()
        self.position = (position or "bottom").strip().lower()
        self._starts = [c["start"] for c in cues]

        scale = SIZE_SCALES.get((size or "medium").lower(), 1.0)
        if self.style in ("kinetik", "hormozi"):
            scale *= 1.15
        elif self.style in ("default", "sinema"):
            scale *= 0.92

        default_highlights = {
            "casual": (255, 77, 79, 255),
            "default": (250, 204, 21, 255),
            "pill": (56, 189, 248, 255),
            "glow": (20, 184, 166, 255),
            "kinetik": (255, 224, 51, 255),
            "hormozi": (34, 197, 94, 255),
            "karaoke_box": (249, 115, 22, 255),
            "neon_magenta": (244, 63, 94, 255),
            "sinema": (251, 191, 36, 255),
            "outline_tebal": (250, 204, 21, 255),
            "retro_arcade": (56, 189, 248, 255),
            "glass_frost": (45, 212, 191, 255),
            "fire_pop": (255, 87, 34, 255),
            "minimal_serif": (251, 191, 36, 255),
            "comic_boom": (250, 204, 21, 255),
            "cyber_glitch": (6, 182, 212, 255),
        }
        self._highlight_rgba = _hex_to_rgba(
            highlight_color,
            default_highlights.get(self.style, (255, 224, 51, 255)),
        )
        self._font_size = max(18, int(round(frame_w * 0.066 * scale)))
        stroke_ratio = 0.11
        if self.style in ("casual", "kinetik", "hormozi", "fire_pop", "comic_boom", "retro_arcade"):
            stroke_ratio = 0.15
        elif self.style == "outline_tebal":
            stroke_ratio = 0.19
        elif self.style in ("sinema", "karaoke_box", "minimal_serif", "glass_frost"):
            stroke_ratio = 0.07
        self._stroke_w = max(2, int(round(self._font_size * stroke_ratio)))
        self._font = _load_bold_font(self._font_size)
        self._max_text_w = int(frame_w * 0.86)
        self._cache: Dict[Tuple[int, int], Tuple[int, int, np.ndarray, np.ndarray]] = {}

    def _find_active_cue(self, t_sec: float) -> Tuple[int, int]:
        if not self.cues:
            return -1, -1
        idx = bisect_right(self._starts, t_sec) - 1
        if idx < 0:
            return -1, -1
        cue = self.cues[idx]
        if t_sec > cue["end"]:
            return -1, -1

        words = cue["words"]
        active_w = len(words) - 1
        for wi, w in enumerate(words):
            if t_sec <= w["end"]:
                active_w = wi
                break
        return idx, active_w

    def _display_token(self, token: str) -> str:
        if self.style in (
            "casual", "glow", "kinetik", "hormozi", "neon_magenta", "outline_tebal",
            "retro_arcade", "fire_pop", "comic_boom", "cyber_glitch",
        ):
            return token.upper()
        return token

    def _wrap_words(self, words: List[Dict], draw) -> List[List[Tuple[int, str]]]:
        space_w = draw.textlength(" ", font=self._font)
        lines: List[List[Tuple[int, str]]] = []
        cur_line: List[Tuple[int, str]] = []
        cur_w = 0.0

        for idx, w in enumerate(words):
            token = self._display_token(w["word"])
            tw = draw.textlength(token, font=self._font)
            projected = tw if not cur_line else cur_w + space_w + tw
            if cur_line and projected > self._max_text_w:
                lines.append(cur_line)
                cur_line = [(idx, token)]
                cur_w = tw
            else:
                cur_line.append((idx, token))
                cur_w = projected

        if cur_line:
            lines.append(cur_line)
        return lines

    def _render_strip(self, cue_idx: int, active_w: int) -> Tuple[int, int, np.ndarray, np.ndarray]:
        from PIL import Image, ImageDraw  # type: ignore

        key = (cue_idx, active_w)
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        cue = self.cues[cue_idx]
        words = cue["words"]

        probe = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        probe_draw = ImageDraw.Draw(probe)
        lines = self._wrap_words(words, probe_draw)

        line_h = int(round(self._font_size * 1.32))
        pad_x = int(round(self._font_size * 0.60))
        pad_y = int(round(self._font_size * 0.36))
        box_h = len(lines) * line_h + pad_y * 2
        margin_top = 12
        strip_h = min(self.frame_h, box_h + margin_top * 2)

        canvas = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        space_w = draw.textlength(" ", font=self._font)

        line_widths: List[float] = []
        for line in lines:
            w_sum = sum(draw.textlength(tok, font=self._font) for _, tok in line)
            w_sum += space_w * max(0, len(line) - 1)
            line_widths.append(w_sum)

        widest = max(line_widths) if line_widths else 0.0
        pill_w = min(self.frame_w - 16, int(round(widest)) + pad_x * 2)
        pill_x0 = max(8, (self.frame_w - pill_w) // 2)
        pill_y0 = margin_top
        pill_x1 = min(self.frame_w - 8, pill_x0 + pill_w)
        pill_y1 = min(strip_h - 4, pill_y0 + box_h)
        radius = max(8, int(round(self._font_size * 0.42)))

        # Container backdrop per style
        if self.style in ("pill", "default"):
            bg_alpha = 160 if self.style == "pill" else 115
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=radius,
                fill=(0, 0, 0, bg_alpha),
            )
        elif self.style == "glow":
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=radius,
                fill=(8, 16, 26, 155),
            )
        elif self.style == "karaoke_box":
            draw.rounded_rectangle(
                [pill_x0 + 2, pill_y0 + 3, pill_x1 + 2, pill_y1 + 3],
                radius=radius,
                fill=(0, 0, 0, 110),
            )
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=radius,
                fill=(255, 255, 255, 240),
            )
        elif self.style == "sinema":
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=6,
                fill=(10, 12, 16, 130),
            )
        elif self.style == "glass_frost":
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=radius,
                fill=(10, 22, 40, 178),
                outline=(148, 226, 213, 130),
                width=2,
            )
        elif self.style == "minimal_serif":
            draw.rounded_rectangle(
                [pill_x0, pill_y0, pill_x1, pill_y1],
                radius=8,
                fill=(8, 10, 16, 118),
            )

        y = pill_y0 + pad_y
        hr, hg, hb, _ = self._highlight_rgba

        for line, lw in zip(lines, line_widths):
            x = (self.frame_w - lw) / 2.0
            for wi, tok in line:
                tw = draw.textlength(tok, font=self._font)
                is_active = wi == active_w

                if is_active and self.style in ("pill", "glow", "karaoke_box", "glass_frost"):
                    wp_x0 = int(round(x - 6))
                    wp_y0 = int(round(y - 3))
                    wp_x1 = int(round(x + tw + 6))
                    wp_y1 = int(round(y + self._font_size * 1.12))
                    if self.style in ("glow", "glass_frost"):
                        draw.rounded_rectangle(
                            [wp_x0 - 3, wp_y0 - 2, wp_x1 + 3, wp_y1 + 2],
                            radius=8,
                            fill=(hr, hg, hb, 95),
                        )
                    draw.rounded_rectangle(
                        [wp_x0, wp_y0, wp_x1, wp_y1],
                        radius=7,
                        fill=(hr, hg, hb, 240),
                    )
                    text_fill = (6, 15, 26, 255) if self.style == "glass_frost" else (255, 255, 255, 255)
                elif is_active and self.style == "comic_boom":
                    wp_x0 = int(round(x - 7))
                    wp_y0 = int(round(y - 4))
                    wp_x1 = int(round(x + tw + 7))
                    wp_y1 = int(round(y + self._font_size * 1.14))
                    draw.rounded_rectangle([wp_x0 + 3, wp_y0 + 3, wp_x1 + 3, wp_y1 + 3], radius=6, fill=(0, 0, 0, 235))
                    draw.rounded_rectangle([wp_x0, wp_y0, wp_x1, wp_y1], radius=6, fill=(hr, hg, hb, 255), outline=(0, 0, 0, 255), width=2)
                    text_fill = (12, 12, 16, 255)
                elif self.style == "karaoke_box":
                    text_fill = (17, 24, 39, 255)
                elif self.style == "neon_magenta":
                    if is_active:
                        draw.text(
                            (x, y),
                            tok,
                            font=self._font,
                            fill=(hr, hg, hb, 140),
                            stroke_width=self._stroke_w + 4,
                            stroke_fill=(hr, hg, hb, 130),
                        )
                    text_fill = (255, 255, 255, 255) if not is_active else (255, 232, 240, 255)
                elif self.style == "fire_pop":
                    if is_active:
                        draw.text(
                            (x, y),
                            tok,
                            font=self._font,
                            fill=(255, 120, 20, 150),
                            stroke_width=self._stroke_w + 4,
                            stroke_fill=(239, 68, 68, 135),
                        )
                    text_fill = (255, 255, 255, 255) if not is_active else (255, 237, 213, 255)
                elif self.style == "cyber_glitch":
                    if is_active:
                        draw.text((x - 3, y), tok, font=self._font, fill=(6, 182, 212, 220))
                        draw.text((x + 3, y), tok, font=self._font, fill=(236, 72, 153, 220))
                    text_fill = (255, 255, 255, 255)
                elif self.style == "retro_arcade":
                    text_fill = (hr, hg, hb, 255) if is_active else (254, 249, 195, 255)
                elif self.style == "minimal_serif":
                    if is_active:
                        uy = int(round(y + self._font_size * 1.08))
                        draw.rounded_rectangle([int(x), uy, int(x + tw), uy + 4], radius=2, fill=(hr, hg, hb, 255))
                    text_fill = (255, 255, 255, 255) if is_active else (226, 232, 240, 235)
                elif self.style == "outline_tebal":
                    text_fill = self._highlight_rgba if is_active else (254, 240, 138, 255)
                elif self.style == "sinema":
                    text_fill = self._highlight_rgba if is_active else (248, 245, 235, 255)
                elif is_active:
                    text_fill = self._highlight_rgba
                else:
                    text_fill = (255, 255, 255, 255)

                if self.style in ("karaoke_box", "glass_frost") or (self.style == "comic_boom" and is_active):
                    draw.text((x, y), tok, font=self._font, fill=text_fill)
                else:
                    shadow_off = 4 if self.style in ("hormozi", "outline_tebal", "retro_arcade") else 2
                    shadow_col = (15, 23, 72, 240) if self.style == "retro_arcade" else (0, 0, 0, 215)
                    draw.text(
                        (x + shadow_off, y + shadow_off + 1),
                        tok,
                        font=self._font,
                        fill=shadow_col,
                        stroke_width=self._stroke_w,
                        stroke_fill=shadow_col,
                    )
                    stroke_col = (hr, hg, hb, 255) if (self.style in ("neon_magenta", "fire_pop") and is_active) else (0, 0, 0, 255)
                    draw.text(
                        (x, y),
                        tok,
                        font=self._font,
                        fill=text_fill,
                        stroke_width=self._stroke_w,
                        stroke_fill=stroke_col,
                    )
                x += tw + space_w
            y += line_h

        rgba = np.asarray(canvas, dtype=np.uint8)
        bgr = rgba[:, :, [2, 1, 0]].astype(np.float32)
        alpha = (rgba[:, :, 3:4].astype(np.float32)) / 255.0

        anchor_ratio = 0.62 if self.position == "middle" else 0.80
        anchor_y = int(round(self.frame_h * anchor_ratio))
        y0 = max(0, min(self.frame_h - strip_h, anchor_y - strip_h // 2))
        y1 = y0 + strip_h

        entry = (y0, y1, bgr, alpha)
        self._cache[key] = entry
        return entry

    def render_onto(self, frame_bgr: np.ndarray, t_sec: float) -> np.ndarray:
        cue_idx, active_w = self._find_active_cue(t_sec)
        if cue_idx < 0:
            return frame_bgr

        y0, y1, fg_bgr, alpha = self._render_strip(cue_idx, active_w)
        roi = frame_bgr[y0:y1, :].astype(np.float32)
        blended = roi * (1.0 - alpha) + fg_bgr * alpha
        frame_bgr[y0:y1, :] = np.clip(blended, 0, 255).astype(np.uint8)
        return frame_bgr


class TitleOverlayRenderer:
    """Opening hook title card shown only at the start of a clip (8 templates, default 3.0s)."""

    def __init__(
        self,
        frame_w: int,
        frame_h: int,
        title: str,
        duration: float = 3.0,
        style: str = "kutipan_terang",
        accent_color: Optional[str] = None,
        size: str = "medium",
    ):
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.title = (title or "").strip()
        self.duration = max(0.0, float(duration))
        self.style = (style or "kutipan_terang").strip().lower()
        scale = SIZE_SCALES.get((size or "medium").lower(), 1.0)
        self._font_size = max(16, int(round(frame_w * 0.058 * scale)))
        self._stroke_w = max(1, int(round(self._font_size * 0.07)))
        self._font = _load_bold_font(self._font_size)
        self._badge_font = _load_bold_font(max(13, int(round(self._font_size * 0.65))))
        self._quote_font = _load_bold_font(max(16, int(round(self._font_size * 1.15))))
        self._max_text_w = int(frame_w * 0.76)

        default_accents = {
            "kutipan_terang": (250, 204, 21, 255),
            "minimal": (255, 224, 51, 255),
            "keramat": (220, 38, 38, 255),
            "glitch": (6, 182, 212, 255),
            "breaking_news": (239, 68, 68, 255),
            "kaca_blur": (20, 184, 166, 255),
            "kuning_tegas": (250, 204, 21, 255),
            "pita_gradien": (245, 158, 11, 255),
            "sorot_kolase": (250, 204, 21, 255),
            "sorot_tembus": (250, 204, 21, 255),
            "sorot_kartu": (250, 204, 21, 255),
            "lebur": (212, 175, 55, 255),
            "tumpuk": (250, 204, 21, 255),
            "pita_garis": (250, 204, 21, 255),
            "kliping": (239, 68, 68, 255),
            "sobek": (250, 204, 21, 255),
            "cari": (20, 20, 24, 255),
            "papan": (245, 158, 11, 255),
            "dialog": (250, 204, 21, 255),
            "elegan": (220, 38, 38, 255),
        }
        self._accent = _hex_to_rgba(
            accent_color,
            default_accents.get(self.style, (250, 204, 21, 255)),
        )
        self._cached_strip: Optional[Tuple[int, int, np.ndarray, np.ndarray]] = None

    def _wrap_title(self, text: str, draw) -> List[str]:
        words = text.split()
        if not words:
            return []
        space_w = draw.textlength(" ", font=self._font)
        lines: List[str] = []
        cur: List[str] = []
        cur_w = 0.0
        for w in words:
            tw = draw.textlength(w, font=self._font)
            projected = tw if not cur else cur_w + space_w + tw
            if cur and projected > self._max_text_w:
                lines.append(" ".join(cur))
                cur = [w]
                cur_w = tw
            else:
                cur.append(w)
                cur_w = projected
        if cur:
            lines.append(" ".join(cur))
        return lines[:3]

    def _build_strip(self) -> Tuple[int, int, np.ndarray, np.ndarray]:
        from PIL import Image, ImageDraw  # type: ignore

        if self._cached_strip is not None:
            return self._cached_strip

        display_text = (
            self.title
            if self.style in ("kutipan_terang", "glitch", "kaca_blur", "sobek", "cari", "dialog", "elegan")
            else self.title.upper()
        )
        probe = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
        probe_draw = ImageDraw.Draw(probe)
        lines = self._wrap_title(display_text, probe_draw)

        line_h = int(round(self._font_size * 1.26))
        pad_x = int(round(self._font_size * 0.78))
        pad_y = int(round(self._font_size * 0.52))
        extra_top = 0
        if self.style == "kutipan_terang":
            extra_top = int(round(self._font_size * 0.55))
        elif self.style == "breaking_news":
            extra_top = int(round(self._font_size * 0.95))

        accent_h = max(4, int(round(self._font_size * 0.18))) if self.style in ("minimal", "pita_gradien") else 0
        box_h = len(lines) * line_h + pad_y * 2 + accent_h
        margin = 14
        strip_h = min(self.frame_h, box_h + margin * 2 + extra_top)

        canvas = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)

        line_widths = [draw.textlength(line, font=self._font) for line in lines]
        widest = max(line_widths) if line_widths else 0.0
        card_w = min(self.frame_w - 24, int(round(widest)) + pad_x * 2)
        x0 = max(12, (self.frame_w - card_w) // 2)
        y0_card = margin + extra_top
        x1 = min(self.frame_w - 12, x0 + card_w)
        y1_card = min(strip_h - 6, y0_card + box_h)
        radius = max(10, int(round(self._font_size * 0.45)))
        ar, ag, ab, _ = self._accent

        if self.style == "kutipan_terang":
            draw.rounded_rectangle([x0 + 3, y0_card + 5, x1 + 3, y1_card + 5], radius=radius, fill=(0, 0, 0, 115))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(255, 255, 255, 245))
            badge_sz = max(24, int(round(self._font_size * 1.18)))
            bx0 = x0 + 12
            by0 = max(2, y0_card - int(round(badge_sz * 0.55)))
            draw.rounded_rectangle([bx0, by0, bx0 + badge_sz, by0 + badge_sz], radius=8, fill=(ar, ag, ab, 255))
            draw.text((bx0 + badge_sz * 0.28, by0 + badge_sz * 0.04), '"', font=self._quote_font, fill=(17, 24, 39, 255))
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(17, 24, 39, 255))
                y += line_h

        elif self.style == "keramat":
            draw.rounded_rectangle([x0 + 4, y0_card + 5, x1 + 4, y1_card + 5], radius=radius, fill=(0, 0, 0, 145))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(ar, ag, ab, 240), outline=(255, 255, 255, 180), width=2)
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(255, 255, 255, 255), stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 200))
                y += line_h

        elif self.style == "glitch":
            draw.rounded_rectangle([x0 - 4, y0_card + 3, x1 - 4, y1_card + 3], radius=radius, fill=(6, 182, 212, 210))
            draw.rounded_rectangle([x0 + 4, y0_card - 2, x1 + 4, y1_card - 2], radius=radius, fill=(236, 72, 153, 210))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(255, 255, 255, 248))
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                lx = (self.frame_w - lw) / 2.0
                draw.text((lx - 1, y), line, font=self._font, fill=(6, 182, 212, 150))
                draw.text((lx + 1, y), line, font=self._font, fill=(236, 72, 153, 150))
                draw.text((lx, y), line, font=self._font, fill=(15, 23, 42, 255))
                y += line_h

        elif self.style == "breaking_news":
            # TV News badge tab on top + dark crisp broadcast bar
            tag_label = "SOROTAN"
            tag_w = int(round(draw.textlength(tag_label, font=self._badge_font))) + 22
            tag_h = max(20, int(round(self._font_size * 0.92)))
            tx0 = x0 + 6
            ty0 = max(2, y0_card - tag_h + 2)
            draw.rounded_rectangle([tx0, ty0, tx0 + tag_w, ty0 + tag_h + 4], radius=6, fill=(ar, ag, ab, 255))
            draw.text((tx0 + 11, ty0 + 3), tag_label, font=self._badge_font, fill=(255, 255, 255, 255))
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=8, fill=(0, 0, 0, 140))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=8, fill=(12, 15, 22, 240), outline=(ar, ag, ab, 255), width=2)
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(255, 255, 255, 255))
                y += line_h

        elif self.style == "kaca_blur":
            # Dark frosted glass card with bright vertical teal accent bar on left
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=radius, fill=(0, 0, 0, 100))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(11, 22, 36, 205), outline=(148, 163, 184, 110), width=1)
            bar_w = max(5, int(round(self._font_size * 0.22)))
            draw.rounded_rectangle([x0 + 8, y0_card + 10, x0 + 8 + bar_w, y1_card - 10], radius=4, fill=(ar, ag, ab, 255))
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0 + 4, y), line, font=self._font, fill=(241, 245, 249, 255))
                y += line_h

        elif self.style == "kuning_tegas":
            # Solid high-contrast poster yellow card with thick black frame & black uppercase text
            draw.rounded_rectangle([x0 + 4, y0_card + 5, x1 + 4, y1_card + 5], radius=radius, fill=(0, 0, 0, 210))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(ar, ag, ab, 250), outline=(15, 15, 18, 255), width=3)
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(15, 15, 18, 255))
                y += line_h

        elif self.style == "pita_gradien":
            # Deep ocean-teal cinema ribbon with warm gold accent stripe
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=radius, fill=(0, 0, 0, 130))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(13, 42, 56, 235), outline=(ar, ag, ab, 240), width=2)
            bar_pad = max(18, radius)
            draw.rounded_rectangle([x0 + bar_pad, y1_card - 8 - accent_h, x1 - bar_pad, y1_card - 8], radius=3, fill=(ar, ag, ab, 255))
            y = y0_card + pad_y - 2
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(255, 255, 255, 255), stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 200))
                y += line_h

        elif self.style == "sorot_kolase":
            # Editorial cream collage poster with vibrant red top-right tape & gold bottom highlight slab
            draw.rounded_rectangle([x0 + 4, y0_card + 5, x1 + 4, y1_card + 5], radius=10, fill=(0, 0, 0, 130))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=10, fill=(247, 242, 230, 248), outline=(17, 24, 39, 220), width=2)
            tape_w = max(36, int((x1 - x0) * 0.28))
            draw.rounded_rectangle([x1 - tape_w - 6, y0_card - 5, x1 - 6, y0_card + 11], radius=4, fill=(220, 38, 38, 240))
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                if idx == len(lines) - 1:
                    draw.rounded_rectangle([lx - 8, y - 2, lx + lw + 8, y + self._font_size * 1.12], radius=5, fill=(ar, ag, ab, 255))
                draw.text((lx, y), line, font=self._font, fill=(15, 18, 25, 255))
                y += line_h

        elif self.style == "sorot_tembus":
            # Giant bold gold-amber editorial headline + sleek dark bottom ribbon
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                if idx == len(lines) - 1 and len(lines) > 1:
                    draw.rounded_rectangle([lx - 10, y - 2, lx + lw + 10, y + self._font_size * 1.12], radius=6, fill=(10, 12, 18, 230), outline=(ar, ag, ab, 220), width=1)
                    draw.text((lx, y), line, font=self._font, fill=(255, 255, 255, 255))
                else:
                    draw.text((lx + 3, y + 4), line, font=self._font, fill=(0, 0, 0, 220), stroke_width=self._stroke_w + 1, stroke_fill=(0, 0, 0, 230))
                    draw.text((lx, y), line, font=self._font, fill=(ar, ag, ab, 255), stroke_width=self._stroke_w, stroke_fill=(15, 12, 8, 255))
                y += line_h

        elif self.style == "sorot_kartu":
            # Sleek translucent dark card with warm gold frame & glowing gold headline
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=12, fill=(0, 0, 0, 125))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=12, fill=(12, 16, 26, 200), outline=(ar, ag, ab, 245), width=2)
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                col = (ar, ag, ab, 255) if idx == 0 else (255, 255, 255, 255)
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=col, stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 210))
                y += line_h

        elif self.style == "lebur":
            # Minimal cinematic wide soft dark fade with silver-to-gold letters
            draw.rounded_rectangle([x0 - 8, y0_card, x1 + 8, y1_card], radius=radius, fill=(6, 8, 14, 150))
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                col = (ar, ag, ab, 255) if idx == len(lines) - 1 else (226, 232, 240, 245)
                draw.text((lx + 2, y + 2), line, font=self._font, fill=(0, 0, 0, 175))
                draw.text((lx, y), line, font=self._font, fill=col)
                y += line_h

        elif self.style == "tumpuk":
            # Stacked bold white top line + solid electric yellow slab behind bottom line
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                if idx == len(lines) - 1:
                    draw.rounded_rectangle([lx - 10 + 3, y + 2, lx + lw + 10 + 3, y + self._font_size * 1.15 + 3], radius=5, fill=(0, 0, 0, 190))
                    draw.rounded_rectangle([lx - 10, y - 1, lx + lw + 10, y + self._font_size * 1.14], radius=5, fill=(ar, ag, ab, 255))
                    draw.text((lx, y), line, font=self._font, fill=(14, 15, 20, 255))
                else:
                    draw.text((lx + 3, y + 3), line, font=self._font, fill=(0, 0, 0, 225), stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 230))
                    draw.text((lx, y), line, font=self._font, fill=(255, 255, 255, 255), stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 235))
                y += line_h

        elif self.style == "pita_garis":
            # Police / Caution yellow-and-black hazard tape banner
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=4, fill=(0, 0, 0, 160))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=4, fill=(18, 18, 20, 245))
            stripe_h = max(6, int(self._font_size * 0.26))
            for sx in range(x0, x1, 18):
                draw.polygon([(sx, y0_card), (min(x1, sx + 9), y0_card), (min(x1, sx + 4), y0_card + stripe_h), (max(x0, sx - 5), y0_card + stripe_h)], fill=(ar, ag, ab, 255))
                draw.polygon([(sx, y1_card - stripe_h), (min(x1, sx + 9), y1_card - stripe_h), (min(x1, sx + 4), y1_card), (max(x0, sx - 5), y1_card)], fill=(ar, ag, ab, 255))
            draw.rectangle([x0, y0_card + stripe_h, x1, y1_card - stripe_h], fill=(ar, ag, ab, 250))
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(14, 15, 18, 255))
                y += line_h

        elif self.style == "kliping":
            # Magazine ransom-cutout mosaic tiles (alternating white, red, royal blue, yellow)
            palette = [
                ((255, 255, 255, 250), (15, 18, 25, 255)),
                ((220, 38, 38, 250), (255, 255, 255, 255)),
                ((37, 99, 235, 250), (255, 255, 255, 255)),
                ((ar, ag, ab, 250), (15, 18, 25, 255)),
            ]
            y = y0_card + pad_y
            sp = draw.textlength(" ", font=self._font)
            tile_idx = 0
            for line in lines:
                toks = line.split()
                t_ws = [draw.textlength(t, font=self._font) + 14 for t in toks]
                total_w = sum(t_ws) + max(0, len(toks) - 1) * 5
                lx = (self.frame_w - total_w) / 2.0
                for tok, tw_box in zip(toks, t_ws):
                    bg_c, fg_c = palette[tile_idx % len(palette)]
                    y_jit = -2 if (tile_idx % 2 == 0) else 2
                    draw.rounded_rectangle([lx + 2, y + y_jit + 2, lx + tw_box + 2, y + y_jit + self._font_size * 1.16 + 2], radius=4, fill=(0, 0, 0, 175))
                    draw.rounded_rectangle([lx, y + y_jit, lx + tw_box, y + y_jit + self._font_size * 1.16], radius=4, fill=bg_c)
                    draw.text((lx + 7, y + y_jit + 1), tok, font=self._font, fill=fg_c)
                    lx += tw_box + 5
                    tile_idx += 1
                y += line_h

        elif self.style == "sobek":
            # Cream torn-paper note strips + bright highlighter marker on last word
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                strip_x0 = int(lx - 14)
                strip_x1 = int(lx + lw + 14)
                strip_y0 = int(y - 3)
                strip_y1 = int(y + self._font_size * 1.15)
                draw.rectangle([strip_x0 + 3, strip_y0 + 3, strip_x1 + 3, strip_y1 + 3], fill=(0, 0, 0, 130))
                draw.rectangle([strip_x0, strip_y0, strip_x1, strip_y1], fill=(252, 248, 238, 250))
                # Marker highlight on the final word of the final line
                if idx == len(lines) - 1:
                    parts = line.split()
                    if parts:
                        last_w = draw.textlength(parts[-1], font=self._font)
                        draw.rounded_rectangle([lx + lw - last_w - 4, y + 1, lx + lw + 4, strip_y1 - 2], radius=3, fill=(ar, ag, ab, 225))
                draw.text((lx, y), line, font=self._font, fill=(18, 20, 26, 255))
                y += line_h

        elif self.style == "cari":
            # Authentic white Search Bar pill with magnifying glass left + circular up-arrow button right
            bar_x0 = max(14, x0 - 12)
            bar_x1 = min(self.frame_w - 14, x1 + 12)
            bar_r = max(18, (y1_card - y0_card) // 2)
            draw.rounded_rectangle([bar_x0 + 3, y0_card + 4, bar_x1 + 3, y1_card + 4], radius=bar_r, fill=(0, 0, 0, 125))
            draw.rounded_rectangle([bar_x0, y0_card, bar_x1, y1_card], radius=bar_r, fill=(255, 255, 255, 248))
            # Left magnifying glass icon
            ic_cy = (y0_card + y1_card) // 2
            ic_cx = bar_x0 + 20
            draw.ellipse([ic_cx - 6, ic_cy - 7, ic_cx + 5, ic_cy + 4], outline=(100, 116, 139, 255), width=2)
            draw.line([ic_cx + 4, ic_cy + 3, ic_cx + 9, ic_cy + 8], fill=(100, 116, 139, 255), width=2)
            # Right circular dark send button
            btn_r = max(10, int(self._font_size * 0.56))
            bcx = bar_x1 - btn_r - 8
            draw.ellipse([bcx - btn_r, ic_cy - btn_r, bcx + btn_r, ic_cy + btn_r], fill=(17, 24, 39, 255))
            draw.line([bcx, ic_cy + 5, bcx, ic_cy - 5], fill=(255, 255, 255, 255), width=2)
            draw.line([bcx - 4, ic_cy - 1, bcx, ic_cy - 5], fill=(255, 255, 255, 255), width=2)
            draw.line([bcx + 4, ic_cy - 1, bcx, ic_cy - 5], fill=(255, 255, 255, 255), width=2)
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(17, 24, 39, 255))
                y += line_h

        elif self.style == "papan":
            # Airport mechanical split-flap departure board
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=10, fill=(0, 0, 0, 160))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=10, fill=(14, 16, 20, 248), outline=(55, 65, 81, 220), width=2)
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                # Draw subtle flip-board horizontal split line through middle of row
                mid_y = int(y + self._font_size * 0.56)
                draw.rounded_rectangle([lx - 6, y - 2, lx + lw + 6, y + self._font_size * 1.12], radius=4, fill=(26, 30, 38, 255), outline=(45, 52, 64, 220), width=1)
                col = (ar, ag, ab, 255) if idx == len(lines) - 1 else (241, 245, 249, 255)
                draw.text((lx, y), line, font=self._font, fill=col)
                draw.line([lx - 6, mid_y, lx + lw + 6, mid_y], fill=(10, 12, 16, 175), width=1)
                y += line_h

        elif self.style == "dialog":
            # Retro 16-bit RPG blue dialogue box with golden double frame & pixel hearts
            draw.rounded_rectangle([x0 + 4, y0_card + 5, x1 + 4, y1_card + 5], radius=6, fill=(0, 0, 0, 180))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=6, fill=(38, 43, 138, 245), outline=(ar, ag, ab, 255), width=3)
            draw.rounded_rectangle([x0 + 4, y0_card + 4, x1 - 4, y1_card - 4], radius=4, outline=(255, 255, 255, 190), width=1)
            # 3 mini pink pixel hearts at top-right
            for hi in range(3):
                hx = x1 - 14 - hi * 11
                hy = y0_card - 5
                draw.rounded_rectangle([hx, hy, hx + 8, hy + 8], radius=3, fill=(236, 72, 153, 255), outline=(255, 255, 255, 220), width=1)
            y = y0_card + pad_y
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(255, 255, 255, 255))
                y += line_h

        elif self.style == "elegan":
            # Warm ivory editorial magazine card with crimson accent underline
            draw.rounded_rectangle([x0 + 3, y0_card + 5, x1 + 3, y1_card + 5], radius=12, fill=(0, 0, 0, 115))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=12, fill=(246, 240, 229, 250), outline=(214, 204, 188, 220), width=1)
            y = y0_card + pad_y
            for idx, (line, lw) in enumerate(zip(lines, line_widths)):
                lx = (self.frame_w - lw) / 2.0
                draw.text((lx, y), line, font=self._font, fill=(24, 24, 27, 255))
                if idx == len(lines) - 1:
                    uy = int(y + self._font_size * 1.12)
                    draw.rounded_rectangle([lx, uy, lx + lw, uy + 4], radius=2, fill=(ar, ag, ab, 240))
                y += line_h

        else:
            # minimal: dark sleek charcoal card with accent border & top accent bar
            draw.rounded_rectangle([x0 + 3, y0_card + 4, x1 + 3, y1_card + 4], radius=radius, fill=(0, 0, 0, 110))
            draw.rounded_rectangle([x0, y0_card, x1, y1_card], radius=radius, fill=(16, 16, 20, 225), outline=(ar, ag, ab, 235), width=2)
            bar_pad = max(14, radius)
            draw.rounded_rectangle([x0 + bar_pad, y0_card + 6, x1 - bar_pad, y0_card + 6 + accent_h], radius=max(2, accent_h // 2), fill=(ar, ag, ab, 255))
            y = y0_card + pad_y + accent_h + 2
            for line, lw in zip(lines, line_widths):
                draw.text(((self.frame_w - lw) / 2.0, y), line, font=self._font, fill=(255, 255, 255, 255), stroke_width=self._stroke_w, stroke_fill=(0, 0, 0, 230))
                y += line_h

        rgba = np.asarray(canvas, dtype=np.uint8)
        bgr = rgba[:, :, [2, 1, 0]].astype(np.float32)
        alpha = (rgba[:, :, 3:4].astype(np.float32)) / 255.0

        top_y = int(round(self.frame_h * 0.08))
        y0 = max(0, min(self.frame_h - strip_h, top_y))
        y1 = y0 + strip_h

        self._cached_strip = (y0, y1, bgr, alpha)
        return self._cached_strip

    def render_onto(self, frame_bgr: np.ndarray, t_sec: float) -> np.ndarray:
        if not self.title or self.duration <= 0.0 or t_sec < 0.0 or t_sec >= self.duration:
            return frame_bgr

        fade_in = min(0.25, self.duration * 0.2)
        fade_out = min(0.35, self.duration * 0.25)
        if t_sec < fade_in and fade_in > 0:
            opacity = t_sec / fade_in
        elif t_sec > self.duration - fade_out and fade_out > 0:
            opacity = max(0.0, (self.duration - t_sec) / fade_out)
        else:
            opacity = 1.0

        if opacity <= 0.01:
            return frame_bgr

        y0, y1, fg_bgr, base_alpha = self._build_strip()
        alpha = base_alpha * float(opacity)
        roi = frame_bgr[y0:y1, :].astype(np.float32)
        blended = roi * (1.0 - alpha) + fg_bgr * alpha
        frame_bgr[y0:y1, :] = np.clip(blended, 0, 255).astype(np.uint8)
        return frame_bgr


def _horizontal_gradient_array(
    width: int,
    height: int,
    stops: List[Tuple[float, Tuple[int, int, int]]],
    alpha: int = 255,
) -> np.ndarray:
    """Create an HxWx4 uint8 RGBA horizontal linear gradient array."""
    w = max(1, int(width))
    h = max(1, int(height))
    t = np.linspace(0.0, 1.0, w, dtype=np.float32)
    rgb = np.zeros((w, 3), dtype=np.float32)
    ordered = sorted(stops, key=lambda s: s[0])
    for idx in range(len(ordered) - 1):
        p0, c0 = ordered[idx]
        p1, c1 = ordered[idx + 1]
        if idx == len(ordered) - 2:
            mask = (t >= p0) & (t <= p1)
        else:
            mask = (t >= p0) & (t < p1)
        if not np.any(mask):
            continue
        span = max(1e-6, p1 - p0)
        frac = ((t[mask] - p0) / span)[:, None]
        c0_arr = np.array(c0, dtype=np.float32)[None, :]
        c1_arr = np.array(c1, dtype=np.float32)[None, :]
        rgb[mask] = c0_arr * (1.0 - frac) + c1_arr * frac

    row = np.zeros((1, w, 4), dtype=np.uint8)
    row[0, :, :3] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    row[0, :, 3] = int(np.clip(alpha, 0, 255))
    return np.repeat(row, h, axis=0)


class WatermarkOverlayRenderer:
    """Colorful yet refined frosted-glass cinema watermark in the top-right safe area."""

    def __init__(self, frame_w: int, frame_h: int, text: str):
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.text = (text or "").strip()[:40]
        self._cached: Optional[Tuple[int, int, np.ndarray, np.ndarray]] = None

    def _build(self) -> Tuple[int, int, np.ndarray, np.ndarray]:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore

        if self._cached is not None:
            return self._cached

        fsize = max(13, int(round(self.frame_w * 0.036)))
        max_pill_w = max(120, self.frame_w - 28)
        tmp_draw = ImageDraw.Draw(Image.new("RGBA", (16, 16), (0, 0, 0, 0)))

        # Auto-scale slightly so long custom watermarks never overflow narrow frames.
        while True:
            font = _load_bold_font(fsize)
            bx0, by0, bx1, by1 = tmp_draw.textbbox((0, 0), self.text, font=font)
            text_w = max(1, int(round(bx1 - bx0)))
            text_h = max(1, int(round(by1 - by0)))
            icon_sz = max(14, int(round(fsize * 1.04)))
            gap = max(6, int(round(fsize * 0.42)))
            pad_l = max(8, int(round(fsize * 0.50)))
            pad_r = max(11, int(round(fsize * 0.72)))
            pad_y = max(5, int(round(fsize * 0.36)))
            pill_w = pad_l + icon_sz + gap + text_w + pad_r
            pill_h = max(icon_sz, text_h) + pad_y * 2
            if pill_w <= max_pill_w or fsize <= 11:
                break
            fsize -= 1

        glow_pad = 8
        margin_r = max(12, int(round(self.frame_w * 0.032)))
        strip_h = pill_h + glow_pad * 2
        px0 = max(glow_pad, self.frame_w - margin_r - pill_w)
        py0 = glow_pad
        px1 = min(self.frame_w - glow_pad, px0 + pill_w)
        py1 = py0 + pill_h
        actual_pw = max(1, px1 - px0)
        radius = pill_h // 2
        border_w = 2 if self.frame_w >= 480 else 1

        accent_stops = [
            (0.00, (45, 212, 191)),   # teal bright
            (0.42, (56, 189, 248)),   # sky cyan
            (0.75, (167, 139, 250)),  # soft violet
            (1.00, (251, 191, 36)),   # warm amber gold
        ]
        text_stops = [
            (0.00, (153, 246, 228)),  # mint cyan
            (0.38, (248, 250, 252)),  # crisp pearl white
            (0.72, (186, 230, 253)),  # sky ice
            (1.00, (253, 230, 138)),  # champagne gold
        ]

        canvas = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))

        # 1. Soft ambient colorful glow behind pill
        glow_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        glow_grad = Image.fromarray(_horizontal_gradient_array(actual_pw, pill_h, accent_stops, alpha=88), mode="RGBA")
        outer_mask = Image.new("L", (actual_pw, pill_h), 0)
        ImageDraw.Draw(outer_mask).rounded_rectangle([0, 0, actual_pw - 1, pill_h - 1], radius=radius, fill=255)
        glow_layer.paste(glow_grad, (px0, py0), outer_mask)
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=4))
        canvas = Image.alpha_composite(canvas, glow_layer)

        # 2. Translucent frosted midnight-ocean glass fill + subtle top sheen
        glass_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glass_layer)
        gdraw.rounded_rectangle([px0, py0, px1 - 1, py1 - 1], radius=radius, fill=(8, 18, 34, 152))
        sheen_h = max(2, pill_h // 2)
        sheen_mask = Image.new("L", (actual_pw, pill_h), 0)
        ImageDraw.Draw(sheen_mask).rounded_rectangle(
            [border_w, border_w, actual_pw - 1 - border_w, sheen_h],
            radius=max(2, radius - border_w),
            fill=34,
        )
        sheen_tint = Image.fromarray(_horizontal_gradient_array(actual_pw, pill_h, text_stops, alpha=255), mode="RGBA")
        sheen_box = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        sheen_box.paste(sheen_tint, (px0, py0), sheen_mask)
        glass_layer = Image.alpha_composite(glass_layer, sheen_box)
        canvas = Image.alpha_composite(canvas, glass_layer)

        # 3. Crisp colorful gradient border ring
        inner_mask = Image.new("L", (actual_pw, pill_h), 0)
        if actual_pw > border_w * 2 + 2 and pill_h > border_w * 2 + 2:
            ImageDraw.Draw(inner_mask).rounded_rectangle(
                [border_w, border_w, actual_pw - 1 - border_w, pill_h - 1 - border_w],
                radius=max(1, radius - border_w),
                fill=255,
            )
        border_arr = np.clip(
            np.asarray(outer_mask, dtype=np.int16) - np.asarray(inner_mask, dtype=np.int16), 0, 255
        ).astype(np.uint8)
        border_mask = Image.fromarray(border_arr, mode="L")
        border_grad = Image.fromarray(_horizontal_gradient_array(actual_pw, pill_h, accent_stops, alpha=215), mode="RGBA")
        border_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        border_layer.paste(border_grad, (px0, py0), border_mask)
        canvas = Image.alpha_composite(canvas, border_layer)

        # 4. Mini colorful Play-Aperture emblem on left side of pill
        ix0 = px0 + pad_l
        iy0 = py0 + (pill_h - icon_sz) // 2
        icon_mask = Image.new("L", (icon_sz, icon_sz), 0)
        ImageDraw.Draw(icon_mask).rounded_rectangle(
            [0, 0, icon_sz - 1, icon_sz - 1],
            radius=max(3, icon_sz // 3),
            fill=255,
        )
        icon_grad = Image.fromarray(_horizontal_gradient_array(icon_sz, icon_sz, accent_stops, alpha=242), mode="RGBA")
        icon_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        icon_layer.paste(icon_grad, (ix0, iy0), icon_mask)
        tri_pad_x = icon_sz * 0.34
        tri_pad_y = icon_sz * 0.25
        tri = [
            (ix0 + tri_pad_x, iy0 + tri_pad_y),
            (ix0 + icon_sz - tri_pad_x * 0.72, iy0 + icon_sz * 0.5),
            (ix0 + tri_pad_x, iy0 + icon_sz - tri_pad_y),
        ]
        ImageDraw.Draw(icon_layer).polygon(tri, fill=(5, 12, 24, 245))
        canvas = Image.alpha_composite(canvas, icon_layer)

        # 5. Soft shadow + colorful gradient text
        tx = ix0 + icon_sz + gap - bx0
        ty = py0 + (pill_h - text_h) / 2.0 - by0

        shadow_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        ImageDraw.Draw(shadow_layer).text(
            (tx, ty + 1.0),
            self.text,
            font=font,
            fill=(0, 0, 0, 140),
            stroke_width=1,
            stroke_fill=(0, 0, 0, 110),
        )
        canvas = Image.alpha_composite(canvas, shadow_layer)

        text_mask_full = Image.new("L", (self.frame_w, strip_h), 0)
        ImageDraw.Draw(text_mask_full).text((tx, ty), self.text, font=font, fill=255)
        tx0_crop = max(0, int(round(ix0 + icon_sz + gap)) - 2)
        tx1_crop = min(self.frame_w, tx0_crop + text_w + 6)
        grad_w = max(1, tx1_crop - tx0_crop)
        text_grad = Image.fromarray(_horizontal_gradient_array(grad_w, strip_h, text_stops, alpha=244), mode="RGBA")
        text_layer = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        text_mask_crop = text_mask_full.crop((tx0_crop, 0, tx1_crop, strip_h))
        text_layer.paste(text_grad, (tx0_crop, 0), text_mask_crop)
        canvas = Image.alpha_composite(canvas, text_layer)

        rgba = np.asarray(canvas, dtype=np.uint8)
        bgr = rgba[:, :, [2, 1, 0]].astype(np.float32)
        alpha = (rgba[:, :, 3:4].astype(np.float32)) / 255.0
        y0 = max(0, int(round(self.frame_h * 0.024)) - glow_pad)
        y1 = min(self.frame_h, y0 + strip_h)
        self._cached = (y0, y1, bgr[: y1 - y0], alpha[: y1 - y0])
        return self._cached

    def render_onto(self, frame_bgr: np.ndarray) -> np.ndarray:
        if not self.text:
            return frame_bgr
        y0, y1, fg_bgr, alpha = self._build()
        roi = frame_bgr[y0:y1, :].astype(np.float32)
        frame_bgr[y0:y1, :] = np.clip(roi * (1.0 - alpha) + fg_bgr * alpha, 0, 255).astype(np.uint8)
        return frame_bgr


class CTAOverlayRenderer:
    """Closing call-to-action pill shown during the final 2.5 seconds of a clip."""

    def __init__(self, frame_w: int, frame_h: int, clip_duration: float, text: str = "Follow untuk part selanjutnya!"):
        self.frame_w = frame_w
        self.frame_h = frame_h
        self.clip_duration = max(0.0, float(clip_duration))
        self.cta_duration = min(2.5, max(0.0, self.clip_duration * 0.25))
        self.text = (text or "Follow untuk part selanjutnya!").strip()[:50]
        self._cached: Optional[Tuple[int, int, np.ndarray, np.ndarray]] = None

    def _build(self) -> Tuple[int, int, np.ndarray, np.ndarray]:
        from PIL import Image, ImageDraw  # type: ignore

        if self._cached is not None:
            return self._cached

        fsize = max(15, int(round(self.frame_w * 0.044)))
        font = _load_bold_font(fsize)
        pad_x, pad_y = 18, 10
        strip_h = fsize + pad_y * 2 + 12
        canvas = Image.new("RGBA", (self.frame_w, strip_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        tw = draw.textlength(self.text, font=font)
        pw = min(self.frame_w - 24, int(round(tw)) + pad_x * 2)
        x0 = (self.frame_w - pw) // 2
        y0_box = 4
        draw.rounded_rectangle(
            [x0, y0_box, x0 + pw, y0_box + fsize + pad_y * 2],
            radius=999,
            fill=(20, 184, 166, 238),
            outline=(255, 255, 255, 200),
            width=2,
        )
        draw.text(
            ((self.frame_w - tw) / 2.0, y0_box + pad_y - 1),
            self.text,
            font=font,
            fill=(255, 255, 255, 255),
        )
        rgba = np.asarray(canvas, dtype=np.uint8)
        bgr = rgba[:, :, [2, 1, 0]].astype(np.float32)
        alpha = (rgba[:, :, 3:4].astype(np.float32)) / 255.0
        y0 = max(0, int(round(self.frame_h * 0.90)) - strip_h // 2)
        y1 = min(self.frame_h, y0 + strip_h)
        self._cached = (y0, y1, bgr[: y1 - y0], alpha[: y1 - y0])
        return self._cached

    def render_onto(self, frame_bgr: np.ndarray, t_sec: float) -> np.ndarray:
        start_t = self.clip_duration - self.cta_duration
        if self.cta_duration <= 0.1 or t_sec < start_t:
            return frame_bgr
        opacity = min(1.0, (t_sec - start_t) / 0.3)
        y0, y1, fg_bgr, base_alpha = self._build()
        alpha = base_alpha * float(opacity)
        roi = frame_bgr[y0:y1, :].astype(np.float32)
        frame_bgr[y0:y1, :] = np.clip(roi * (1.0 - alpha) + fg_bgr * alpha, 0, 255).astype(np.uint8)
        return frame_bgr
