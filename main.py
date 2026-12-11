"""CLI entry point.

Usage:
    python main.py "https://www.youtube.com/watch?v=..." \
        --num-clips 3 --aspect-ratio 9:16
"""
import argparse
import json
import os
import sys

# macOS Homebrew Python 3.10 may fail to load pyexpat against /usr/lib/libexpat.1.dylib,
# breaking platform.mac_ver() / truststore / huggingface_hub. Re-exec once with Homebrew's expat.
if __name__ == "__main__" and sys.platform == "darwin" and not os.environ.get("_SHORTS_EXPAT_REEXEC"):
    try:
        import pyexpat  # noqa: F401
    except ImportError:
        for _expat_dir in ("/opt/homebrew/opt/expat/lib", "/usr/local/opt/expat/lib"):
            if os.path.isdir(_expat_dir):
                _env = dict(os.environ)
                _prev = _env.get("DYLD_LIBRARY_PATH", "")
                _env["DYLD_LIBRARY_PATH"] = f"{_expat_dir}:{_prev}" if _prev else _expat_dir
                _env["_SHORTS_EXPAT_REEXEC"] = "1"
                os.execvpe(sys.executable, [sys.executable, *sys.argv], _env)

# Windows uses 'charmap' by default, which can't encode Unicode characters
# like →. Reconfigure stdout/stderr to UTF-8 so output works on all platforms.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from shorts_generator import generate_shorts
from shorts_generator.config import default_mode


def main() -> int:
    parser = argparse.ArgumentParser(description="AI YouTube Shorts Generator")
    parser.add_argument("url", help="YouTube URL, file:// URL, or local file path")
    parser.add_argument(
        "--mode",
        choices=["api", "local"],
        default=None,
        help="api (MuAPI) or local (yt-dlp + faster-whisper + Gemini/OpenAI + active-speaker ffmpeg crop). Defaults automatically based on .env.",
    )
    parser.add_argument("--num-clips", type=int, default=3, help="How many shorts to render (default: 3)")
    parser.add_argument("--aspect-ratio", default="9:16", help="Output aspect ratio (default: 9:16)")
    parser.add_argument("--format", default="720", help="Source download resolution: 360 / 480 / 720 / 1080 (default: 720)")
    parser.add_argument("--language", default=None, help="Force Whisper language code, e.g. 'en' (default: auto-detect)")
    parser.add_argument("--no-subtitles", action="store_true", help="Disable burned-in subtitles in local mode")
    parser.add_argument("--no-title", action="store_true", help="Disable 3-second opening title card in local mode")
    parser.add_argument("--title-duration", type=float, default=3.0, help="Opening title duration in seconds (default: 3.0)")
    parser.add_argument("--output-json", default=None, help="Write the full result JSON to this path")
    args = parser.parse_args()

    resolved_mode = args.mode or default_mode()
    try:
        result = generate_shorts(
            youtube_url=args.url,
            num_clips=args.num_clips,
            aspect_ratio=args.aspect_ratio,
            download_format=args.format,
            language=args.language,
            mode=resolved_mode,
            subtitles=not args.no_subtitles,
            opening_title=not args.no_title,
            title_duration=args.title_duration,
        )
    except Exception as e:
        print(f"\nFAILED: {e}", file=sys.stderr)
        return 1

    print("\n" + "=" * 72)
    print(f"Mode:          {result.get('mode', args.mode)}")
    print(f"Source video:  {result['source_video_url']}")
    print(f"Highlights:    {len(result['highlights'])} candidates → kept top {len(result['shorts'])}")
    print("=" * 72)
    for i, s in enumerate(result["shorts"], 1):
        print(f"\n#{i}  score={s.get('score')}  {s.get('start_time'):.1f}s → {s.get('end_time'):.1f}s")
        print(f"     title:  {s.get('title')}")
        print(f"     hook:   {s.get('hook_sentence')}")
        if s.get("hashtags"):
            print(f"     tags:   {' '.join(s['hashtags'])}")
        if s.get("clip_url"):
            print(f"     clip:   {s['clip_url']}")
        else:
            print(f"     clip:   FAILED ({s.get('error')})")

    if args.output_json:
        with open(args.output_json, "w") as f:
            json.dump(result, f, indent=2)
        print(f"\nFull JSON written to {args.output_json}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
