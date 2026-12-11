"""End-to-end orchestrator.

Two modes:
  * mode="local"  — yt-dlp + faster-whisper + OpenAI or Gemini + YuNet active-speaker
                    ffmpeg/opencv reframing + burned-in subtitles & opening title.
  * mode="api"    — MuAPI does download / transcribe / LLM / autocrop.
"""
from typing import Callable, Dict, List, Optional

from .clipper import crop_highlights
from .config import (
    LLM_PROVIDER,
    default_mode,
    require_api_key,
    require_gemini_key,
    require_openai_key,
)
from .downloader import download_youtube
from .highlights import call_muapi_llm, get_highlights
from .transcriber import transcribe

ProgressFn = Callable[[str, int, str], None]


def _slice_transcript_range(
    transcript: Dict,
    start_sec: Optional[float],
    end_sec: Optional[float],
) -> Dict:
    """Filter transcript segments to [start_sec, end_sec] if the user chose a video slice."""
    if start_sec is None and end_sec is None:
        return transcript
    lo = max(0.0, float(start_sec or 0.0))
    hi = float(end_sec) if end_sec is not None and end_sec > lo else float("inf")
    filtered = [
        s for s in transcript.get("segments", [])
        if float(s.get("end", 0.0)) > lo and float(s.get("start", 0.0)) < hi
    ]
    if not filtered:
        return transcript
    duration = float(transcript.get("duration") or filtered[-1]["end"])
    return {
        **transcript,
        "segments": filtered,
        "duration": min(duration, hi) if hi != float("inf") else duration,
    }


def _run_local(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    subtitles: bool = True,
    opening_title: bool = True,
    title_duration: float = 3.0,
    ai_instruction: Optional[str] = None,
    clip_length: str = "45-90",
    clip_start_sec: Optional[float] = None,
    clip_end_sec: Optional[float] = None,
    layout_mode: str = "auto",
    subtitle_style: str = "casual",
    subtitle_color: Optional[str] = None,
    subtitle_size: str = "medium",
    subtitle_position: str = "bottom",
    title_style: str = "kutipan_terang",
    title_color: Optional[str] = None,
    title_size: str = "medium",
    watermark_text: Optional[str] = None,
    cta_enabled: bool = False,
    cta_text: str = "Follow untuk part selanjutnya!",
    out_dir: Optional[str] = None,
    progress_cb: Optional[ProgressFn] = None,
) -> Dict:
    from .local.clipper import crop_highlights_local
    from .local.downloader import download_youtube_local
    from .local.llm import call_local_llm
    from .local.transcriber import transcribe_local

    def _emit(stage: str, pct: int, msg: str) -> None:
        if progress_cb:
            progress_cb(stage, pct, msg)

    _emit("download", 8, "Mengunduh video YouTube...")
    source_path = download_youtube_local(youtube_url, fmt=download_format)

    _emit("transcribe", 25, "Mentranskripsi audio (Whisper)...")
    transcript = transcribe_local(source_path, language=language)
    if not transcript["segments"]:
        raise RuntimeError(
            "Whisper produced no segments. The video may have no detectable speech."
        )

    analysis_transcript = _slice_transcript_range(transcript, clip_start_sec, clip_end_sec)

    _emit("highlights", 52, "Mencari momen terbaik dengan AI...")
    highlights_result = get_highlights(
        analysis_transcript,
        num_clips=num_clips,
        llm_fn=call_local_llm,
        ai_instruction=ai_instruction,
        clip_length=clip_length,
    )
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    if not all_highlights:
        raise RuntimeError("Highlight generator returned zero clips.")

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    print(f"[pipeline/local] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)

    def _on_clip(idx: int, total: int, title: str) -> None:
        pct = 65 + int(round(((idx - 1) / max(1, total)) * 32))
        _emit("render", pct, f"Merender klip {idx}/{total}: {title}")

    shorts = crop_highlights_local(
        source_path,
        top,
        aspect_ratio=aspect_ratio,
        out_dir=out_dir,
        transcript_segments=transcript["segments"],
        burn_subtitles=subtitles,
        show_opening_title=opening_title,
        title_duration=title_duration,
        layout_mode=layout_mode,
        subtitle_style=subtitle_style,
        subtitle_color=subtitle_color,
        subtitle_size=subtitle_size,
        subtitle_position=subtitle_position,
        title_style=title_style,
        title_color=title_color,
        title_size=title_size,
        watermark_text=watermark_text,
        cta_enabled=cta_enabled,
        cta_text=cta_text,
        progress_cb=_on_clip,
    )

    _emit("done", 100, f"Selesai! {len(shorts)} klip berhasil dibuat.")

    return {
        "mode": "local",
        "source_video_url": source_path,
        "transcript": transcript,
        "highlights": all_highlights,
        "shorts": shorts,
    }


def _run_api(
    youtube_url: str,
    num_clips: int,
    aspect_ratio: str,
    download_format: str,
    language: Optional[str],
    ai_instruction: Optional[str] = None,
    clip_length: str = "45-90",
) -> Dict:
    source_url = download_youtube(youtube_url, fmt=download_format)

    transcript = transcribe(source_url, language=language)
    if not transcript["segments"]:
        raise RuntimeError(
            "Whisper produced no segments. The video may have no detectable speech."
        )

    highlights_result = get_highlights(
        transcript,
        num_clips=num_clips,
        llm_fn=call_muapi_llm,
        ai_instruction=ai_instruction,
        clip_length=clip_length,
    )
    all_highlights: List[Dict] = highlights_result.get("highlights", [])
    if not all_highlights:
        raise RuntimeError("Highlight generator returned zero clips.")

    top = sorted(all_highlights, key=lambda h: int(h.get("score", 0)), reverse=True)[:num_clips]
    print(f"[pipeline] cropping {len(top)} of {len(all_highlights)} candidates", flush=True)

    shorts = crop_highlights(source_url, top, aspect_ratio=aspect_ratio)

    return {
        "mode": "api",
        "source_video_url": source_url,
        "transcript": transcript,
        "highlights": all_highlights,
        "shorts": shorts,
    }


def generate_shorts(
    youtube_url: str,
    num_clips: int = 3,
    aspect_ratio: str = "9:16",
    download_format: str = "720",
    language: Optional[str] = None,
    mode: Optional[str] = None,
    subtitles: bool = True,
    opening_title: bool = True,
    title_duration: float = 3.0,
    ai_instruction: Optional[str] = None,
    clip_length: str = "45-90",
    clip_start_sec: Optional[float] = None,
    clip_end_sec: Optional[float] = None,
    layout_mode: str = "auto",
    subtitle_style: str = "casual",
    subtitle_color: Optional[str] = None,
    subtitle_size: str = "medium",
    subtitle_position: str = "bottom",
    title_style: str = "kutipan_terang",
    title_color: Optional[str] = None,
    title_size: str = "medium",
    watermark_text: Optional[str] = None,
    cta_enabled: bool = False,
    cta_text: str = "Follow untuk part selanjutnya!",
    out_dir: Optional[str] = None,
    progress_cb: Optional[ProgressFn] = None,
) -> Dict:
    """Run the full pipeline and return a structured result."""
    mode = (mode or default_mode()).lower()
    if mode == "local":
        provider = (LLM_PROVIDER or "openai").strip().lower()
        if provider == "openai":
            require_openai_key()
        elif provider == "gemini":
            require_gemini_key()
        else:
            raise RuntimeError(f"Unknown LLM_PROVIDER={provider!r}. Use 'openai' or 'gemini'.")
        return _run_local(
            youtube_url,
            num_clips,
            aspect_ratio,
            download_format,
            language,
            subtitles=subtitles,
            opening_title=opening_title,
            title_duration=title_duration,
            ai_instruction=ai_instruction,
            clip_length=clip_length,
            clip_start_sec=clip_start_sec,
            clip_end_sec=clip_end_sec,
            layout_mode=layout_mode,
            subtitle_style=subtitle_style,
            subtitle_color=subtitle_color,
            subtitle_size=subtitle_size,
            subtitle_position=subtitle_position,
            title_style=title_style,
            title_color=title_color,
            title_size=title_size,
            watermark_text=watermark_text,
            cta_enabled=cta_enabled,
            cta_text=cta_text,
            out_dir=out_dir,
            progress_cb=progress_cb,
        )
    if mode == "api":
        require_api_key()
        return _run_api(
            youtube_url,
            num_clips,
            aspect_ratio,
            download_format,
            language,
            ai_instruction=ai_instruction,
            clip_length=clip_length,
        )
    raise ValueError(f"Unknown mode: {mode!r}. Use 'api' or 'local'.")
