"""Local clipping: ffmpeg subclip + YuNet active-speaker vertical reframing.

Two-pass active-speaker reframing per highlight:
  1. Cut the source video to [start, end] with ffmpeg (frame-accurate H.264 + AAC).
  2. Pass 1 (Analysis):
       - Detect hard scene cuts to segment the clip into shots.
       - Run OpenCV FaceDetectorYN (YuNet) on sampled frames to locate human faces
         and 5 facial landmarks (eyes, nose, mouth corners) while ignoring objects.
       - Track faces per shot and measure mouth/jaw visual speech activity
         (head-motion compensated by subtracting upper-face reference motion).
       - Select the active speaker with bidirectional smoothing + hysteresis.
       - Snap cleanly (virtual camera cut) when switching between distant speakers
         so the camera never pans across empty space or background objects.
  3. Pass 2 (Render):
       - Crop every frame along the planned trajectory and pipe directly into
         ffmpeg to encode H.264 (yuv420p) + mux audio with zero extra temp video.
"""
import os
import subprocess
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from ..config import LOCAL_OUTPUT_DIR
from .subtitles import (
    CTAOverlayRenderer,
    SubtitleOverlayRenderer,
    TitleOverlayRenderer,
    WatermarkOverlayRenderer,
    build_clip_subtitle_cues,
    write_clip_srt,
)

YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/"
    "models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
)
YUNET_MODEL_PATH = (
    Path(__file__).resolve().parents[2]
    / "assets"
    / "models"
    / "face_detection_yunet_2023mar.onnx"
)


def _ratio(aspect_ratio: str) -> float:
    """Parse '9:16' → 9/16, '1:1' → 1.0."""
    try:
        w, h = aspect_ratio.split(":")
        return float(w) / float(h)
    except (ValueError, ZeroDivisionError):
        return 9.0 / 16.0


def _ensure_yunet_model() -> Optional[str]:
    """Return local path to YuNet ONNX model, downloading (~227 KB) if absent."""
    if YUNET_MODEL_PATH.is_file() and YUNET_MODEL_PATH.stat().st_size > 100_000:
        return str(YUNET_MODEL_PATH)
    try:
        YUNET_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = YUNET_MODEL_PATH.with_suffix(".onnx.tmp")
        urllib.request.urlretrieve(YUNET_MODEL_URL, str(tmp_path))
        if tmp_path.stat().st_size > 100_000:
            tmp_path.replace(YUNET_MODEL_PATH)
            return str(YUNET_MODEL_PATH)
        tmp_path.unlink(missing_ok=True)
    except Exception as exc:
        print(f"[clip/local] could not fetch YuNet model: {exc}", flush=True)
    return None


def _cut_subclip(source_path: str, start: float, end: float, out_path: str) -> str:
    """ffmpeg frame-accurate cut [start, end] → H.264 + AAC mp4."""
    source_path = os.path.abspath(os.path.expanduser(source_path))
    out_path = os.path.abspath(os.path.expanduser(out_path))
    duration = max(0.1, end - start)
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", source_path,
        "-t", f"{duration:.3f}",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        out_path,
    ]
    subprocess.run(cmd, check=True)
    return out_path


def _crop_center_ffmpeg(
    source_path: str,
    start: float,
    end: float,
    aspect_ratio: str,
    out_path: str,
) -> str:
    """Fallback single-pass ffmpeg cut + centered crop (H.264 yuv420p)."""
    source_path = os.path.abspath(os.path.expanduser(source_path))
    out_path = os.path.abspath(os.path.expanduser(out_path))
    ratio = _ratio(aspect_ratio)
    duration = max(0.1, end - start)
    vf = (
        f"crop=trunc(min(iw\\,ih*{ratio:.6f})/2)*2:"
        f"trunc(min(ih\\,iw/{ratio:.6f})/2)*2"
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-i", source_path,
        "-t", f"{duration:.3f}",
        "-vf", vf,
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        out_path,
    ]
    subprocess.run(cmd, check=True)
    return out_path


def _extract_normalized_patch(
    gray,
    cx: float,
    cy: float,
    pw: float,
    ph: float,
    out_size: Tuple[int, int],
):
    """Crop an aligned grayscale ROI and zero-mean normalize it for illumination invariance."""
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    h, w = gray.shape[:2]
    x1 = max(0, int(round(cx - pw / 2.0)))
    y1 = max(0, int(round(cy - ph / 2.0)))
    x2 = min(w, int(round(cx + pw / 2.0)))
    y2 = min(h, int(round(cy + ph / 2.0)))
    if x2 - x1 < 4 or y2 - y1 < 4:
        return None
    patch = cv2.resize(gray[y1:y2, x1:x2], out_size, interpolation=cv2.INTER_AREA).astype(np.float32)
    patch -= float(patch.mean())
    return patch


def _detect_faces_yunet(
    detector,
    frame_bgr,
    det_w: int,
    det_h: int,
    src_w: int,
    src_h: int,
    min_score: float = 0.65,
) -> List[Dict]:
    """Run YuNet on downscaled frame and return filtered face detections in source coords."""
    import cv2  # type: ignore

    small = cv2.resize(frame_bgr, (det_w, det_h), interpolation=cv2.INTER_AREA)
    _, raw_faces = detector.detect(small)
    if raw_faces is None or len(raw_faces) == 0:
        return []

    sx = src_w / float(det_w)
    sy = src_h / float(det_h)
    min_face_h = max(24.0, src_h * 0.04)

    detections: List[Dict] = []
    for f in raw_faces:
        score = float(f[-1])
        if score < min_score:
            continue
        x = float(f[0]) * sx
        y = float(f[1]) * sy
        fw = float(f[2]) * sx
        fh = float(f[3]) * sy
        if fh < min_face_h or fw < 16.0:
            continue
        aspect = fw / max(fh, 1.0)
        if aspect < 0.4 or aspect > 1.85:
            continue

        re_x, re_y = float(f[4]) * sx, float(f[5]) * sy
        le_x, le_y = float(f[6]) * sx, float(f[7]) * sy
        rm_x, rm_y = float(f[10]) * sx, float(f[11]) * sy
        lm_x, lm_y = float(f[12]) * sx, float(f[13]) * sy

        detections.append(
            {
                "x": x,
                "y": y,
                "w": fw,
                "h": fh,
                "cx": x + fw / 2.0,
                "cy": y + fh / 2.0,
                "area": fw * fh,
                "score": score,
                "eye_mid": ((re_x + le_x) / 2.0, (re_y + le_y) / 2.0),
                "mouth_mid": ((rm_x + lm_x) / 2.0, (rm_y + lm_y) / 2.0),
            }
        )
    return detections


def _analyze_active_speaker_trajectory(
    in_path: str,
    model_path: str,
    src_w: int,
    src_h: int,
    fps: float,
) -> Tuple[List[Tuple[float, float]], List[Optional[Tuple[Tuple[float, float], Tuple[float, float]]]], int, int]:
    """Pass 1: segment shots, track faces, score mouth speech activity, plan camera (cx, cy).

    Returns:
        (per_frame_centers, num_shots, num_speaker_cuts)
    """
    import cv2  # type: ignore
    import numpy as np  # type: ignore

    cap = cv2.VideoCapture(in_path)
    if not cap.isOpened():
        raise RuntimeError(f"could not open {in_path}")

    det_w = min(640, src_w)
    det_h = max(2, int(round(src_h * det_w / float(src_w))))
    detector = cv2.FaceDetectorYN.create(model_path, "", (det_w, det_h), 0.65, 0.3, 20)

    sample_step = max(1, int(round(fps / 12.0)))
    sample_fps = fps / float(sample_step)

    # Collect per-sample detections + shot boundaries.
    sampled_indices: List[int] = []
    sampled_detections: List[List[Dict]] = []
    shot_starts: List[int] = [0]  # indices into sampled_indices

    prev_hist = None
    prev_tiny = None
    frame_idx = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        if frame_idx % sample_step == 0:
            sample_pos = len(sampled_indices)
            tiny = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
            hsv = cv2.cvtColor(tiny, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [24, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist, 0, 1, cv2.NORM_MINMAX)

            if prev_hist is not None and prev_tiny is not None:
                corr = float(cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL))
                mad = float(np.mean(np.abs(tiny.astype(np.float32) - prev_tiny.astype(np.float32))))
                if corr < 0.72 and mad > 20.0:
                    shot_starts.append(sample_pos)

            prev_hist = hist
            prev_tiny = tiny

            faces = _detect_faces_yunet(detector, frame, det_w, det_h, src_w, src_h)
            if faces:
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                for face in faces:
                    mx, my = face["mouth_mid"]
                    ex, ey = face["eye_mid"]
                    face["mouth_patch"] = _extract_normalized_patch(
                        gray, mx, my, face["w"] * 0.65, face["h"] * 0.45, (32, 24)
                    )
                    face["eye_patch"] = _extract_normalized_patch(
                        gray, ex, ey, face["w"] * 0.65, face["h"] * 0.30, (32, 16)
                    )

            sampled_indices.append(frame_idx)
            sampled_detections.append(faces)

        frame_idx += 1

    cap.release()
    total_frames = frame_idx
    if total_frames == 0:
        return [], [], 0, 0

    num_samples = len(sampled_indices)
    shot_bounds: List[Tuple[int, int]] = []
    for i, start_s in enumerate(shot_starts):
        end_s = shot_starts[i + 1] if i + 1 < len(shot_starts) else num_samples
        if end_s > start_s:
            shot_bounds.append((start_s, end_s))

    # Plan target center per sample, shot by shot (and optional 2-face pairs for split layout).
    sample_targets: List[Tuple[float, float]] = [(src_w / 2.0, src_h / 2.0)] * num_samples
    sample_split_pairs: List[Optional[Tuple[Tuple[float, float], Tuple[float, float]]]] = [None] * num_samples
    sample_cut_flags: List[bool] = [False] * num_samples
    speaker_cuts = 0

    window_half = max(2, int(round(sample_fps * 0.65)))
    min_hold_samples = max(4, int(round(sample_fps * 1.1)))
    confirm_samples = max(2, int(round(sample_fps * 0.35)))
    last_global_center: Optional[Tuple[float, float]] = None

    for shot_i, (s_start, s_end) in enumerate(shot_bounds):
        if shot_i > 0:
            sample_cut_flags[s_start] = True

        # 1) Multi-face tracking within this shot.
        tracks: Dict[int, Dict] = {}
        next_track_id = 1
        frame_track_obs: List[Dict[int, Dict]] = []

        for s in range(s_start, s_end):
            dets = sampled_detections[s]
            obs: Dict[int, Dict] = {}
            used_tracks = set()

            # Greedy nearest-center matching ordered by face confidence.
            for det in sorted(dets, key=lambda d: d["score"], reverse=True):
                best_tid = None
                best_dist = float("inf")
                max_match_dist = max(det["w"], det["h"]) * 1.45

                for tid, tr in tracks.items():
                    if tid in used_tracks:
                        continue
                    if s - tr["last_s"] > max(6, int(round(sample_fps * 1.5))):
                        continue
                    dist = ((det["cx"] - tr["cx"]) ** 2 + (det["cy"] - tr["cy"]) ** 2) ** 0.5
                    if dist < max_match_dist and dist < best_dist:
                        best_dist = dist
                        best_tid = tid

                if best_tid is None:
                    best_tid = next_track_id
                    next_track_id += 1
                    tracks[best_tid] = {
                        "cx": det["cx"],
                        "cy": det["cy"],
                        "last_s": s,
                        "prev_mouth": None,
                        "prev_eye": None,
                        "energies": {},
                        "areas": [],
                    }

                tr = tracks[best_tid]
                speech_energy = 0.0
                mouth_patch = det.get("mouth_patch")
                eye_patch = det.get("eye_patch")

                if mouth_patch is not None and tr["prev_mouth"] is not None:
                    mouth_diff = float(np.mean(np.abs(mouth_patch - tr["prev_mouth"])))
                    eye_diff = 0.0
                    if eye_patch is not None and tr["prev_eye"] is not None:
                        eye_diff = float(np.mean(np.abs(eye_patch - tr["prev_eye"])))
                    # Compensate global head motion / studio flicker with upper-face reference.
                    speech_energy = max(0.0, mouth_diff - 0.55 * eye_diff)

                tr["cx"] = det["cx"]
                tr["cy"] = det["cy"]
                tr["last_s"] = s
                tr["prev_mouth"] = mouth_patch
                tr["prev_eye"] = eye_patch
                tr["energies"][s] = speech_energy
                tr["areas"].append(det["area"])

                used_tracks.add(best_tid)
                obs[best_tid] = {
                    "cx": det["cx"],
                    "cy": det["cy"],
                    "area": det["area"],
                    "score": det["score"],
                    "energy": speech_energy,
                }

            frame_track_obs.append(obs)

        # Free patch buffers immediately to keep RAM tiny.
        for s in range(s_start, s_end):
            for det in sampled_detections[s]:
                det.pop("mouth_patch", None)
                det.pop("eye_patch", None)

        # 2) If zero human faces appear anywhere in this shot, keep last person or center.
        if not tracks:
            fallback = last_global_center if (s_end - s_start) < int(round(sample_fps * 1.2)) and last_global_center else (src_w / 2.0, src_h / 2.0)
            for s in range(s_start, s_end):
                sample_targets[s] = fallback
            continue

        # 3) Compute bidirectional smoothed speech score for each track at each sample.
        shot_len = s_end - s_start
        smoothed_scores: Dict[int, List[float]] = {}
        for tid, tr in tracks.items():
            raw_e = [tr["energies"].get(s_start + k, 0.0) for k in range(shot_len)]
            sm = []
            for k in range(shot_len):
                lo = max(0, k - window_half)
                hi = min(shot_len, k + window_half + 1)
                vals = [raw_e[j] for j in range(lo, hi) if (s_start + j) in tr["energies"]]
                sm.append(sum(vals) / len(vals) if vals else 0.0)
            smoothed_scores[tid] = sm

        # 4) Pick active speaker at every sample with hysteresis + look-ahead confirmation.
        chosen_tids: List[Optional[int]] = [None] * shot_len
        active_tid: Optional[int] = None
        last_switch_k = -min_hold_samples

        for k in range(shot_len):
            obs = frame_track_obs[k]
            if not obs:
                chosen_tids[k] = active_tid
                continue

            if len(obs) == 1:
                only_tid = next(iter(obs.keys()))
                if active_tid is not None and only_tid != active_tid:
                    last_switch_k = k
                active_tid = only_tid
                chosen_tids[k] = active_tid
                continue

            # Multiple people visible (e.g. wide 2-person podcast shot): rank by speech activity.
            def _rank_key(tid: int) -> Tuple[float, float]:
                return (smoothed_scores[tid][k], obs[tid]["area"])

            best_tid = max(obs.keys(), key=_rank_key)
            if active_tid is None or active_tid not in obs:
                active_tid = best_tid
                last_switch_k = k
            elif best_tid != active_tid:
                cur_score = smoothed_scores[active_tid][k]
                cand_score = smoothed_scores[best_tid][k]
                can_switch = (k - last_switch_k) >= min_hold_samples
                strong_margin = cand_score > max(2.0, cur_score * 1.25)

                if can_switch and strong_margin:
                    # Confirm candidate stays ahead over the next short look-ahead window.
                    end_confirm = min(shot_len, k + confirm_samples)
                    wins = sum(
                        1
                        for j in range(k, end_confirm)
                        if smoothed_scores[best_tid][j] >= smoothed_scores[active_tid][j]
                    )
                    if wins >= max(1, (end_confirm - k + 1) // 2):
                        active_tid = best_tid
                        last_switch_k = k

            chosen_tids[k] = active_tid

        # 5) Backfill leading None frames (if face appeared a few frames into the shot).
        first_valid_pos: Optional[Tuple[float, float]] = None
        shot_positions: List[Optional[Tuple[float, float]]] = [None] * shot_len
        prev_tid: Optional[int] = None

        for k in range(shot_len):
            tid = chosen_tids[k]
            obs = frame_track_obs[k]
            pos: Optional[Tuple[float, float]] = None
            if tid is not None and tid in obs:
                pos = (obs[tid]["cx"], obs[tid]["cy"])
            elif obs:
                best_fallback = max(obs.keys(), key=lambda t: obs[t]["area"])
                pos = (obs[best_fallback]["cx"], obs[best_fallback]["cy"])
                tid = best_fallback

            if pos is not None:
                if first_valid_pos is None:
                    first_valid_pos = pos
                if prev_tid is not None and tid != prev_tid and k > 0:
                    prev_pos = shot_positions[k - 1]
                    if prev_pos is not None and abs(pos[0] - prev_pos[0]) > src_w * 0.22:
                        # Clean virtual camera cut between distant speakers — never pan across objects!
                        sample_cut_flags[s_start + k] = True
                        speaker_cuts += 1
                prev_tid = tid
                shot_positions[k] = pos
            elif k > 0 and shot_positions[k - 1] is not None:
                # Hold last speaker face position during temporary occlusion / head turn.
                shot_positions[k] = shot_positions[k - 1]

        # Fill any initial frames before first detected face in this shot.
        fill_pos = first_valid_pos or last_global_center or (src_w / 2.0, src_h / 2.0)
        for k in range(shot_len):
            if shot_positions[k] is None:
                shot_positions[k] = fill_pos

        # 6) Smooth trajectory within each continuous camera segment (between cuts), with deadband.
        deadband_x = src_w * 0.03
        deadband_y = src_h * 0.03
        alpha = 0.18
        cur_x, cur_y = shot_positions[0]  # type: ignore[misc]
        for k in range(shot_len):
            tx, ty = shot_positions[k]  # type: ignore[misc]
            if k > 0 and sample_cut_flags[s_start + k]:
                # Instant snap on virtual speaker cut.
                cur_x, cur_y = tx, ty
            else:
                if abs(tx - cur_x) > deadband_x:
                    cur_x += (tx - cur_x) * alpha
                if abs(ty - cur_y) > deadband_y:
                    cur_y += (ty - cur_y) * alpha
            sample_targets[s_start + k] = (cur_x, cur_y)

            # Record wide 2-speaker pair if 2 distinct faces appear in this shot frame (for split layout).
            obs = frame_track_obs[k]
            if len(obs) >= 2:
                top_two = sorted(obs.values(), key=lambda o: o["area"], reverse=True)[:2]
                top_two.sort(key=lambda o: o["cx"])
                if abs(top_two[1]["cx"] - top_two[0]["cx"]) > src_w * 0.22:
                    sample_split_pairs[s_start + k] = (
                        (top_two[0]["cx"], top_two[0]["cy"]),
                        (top_two[1]["cx"], top_two[1]["cy"]),
                    )

        last_global_center = sample_targets[s_end - 1]

    # Expand per-sample targets back to every video frame (linear interp except on cuts).
    per_frame: List[Tuple[float, float]] = [(src_w / 2.0, src_h / 2.0)] * total_frames
    per_frame_pairs: List[Optional[Tuple[Tuple[float, float], Tuple[float, float]]]] = [None] * total_frames
    for s in range(num_samples):
        f0 = sampled_indices[s]
        f1 = sampled_indices[s + 1] if s + 1 < num_samples else total_frames
        x0, y0 = sample_targets[s]
        pair = sample_split_pairs[s]
        if s + 1 < num_samples and not sample_cut_flags[s + 1]:
            x1, y1 = sample_targets[s + 1]
            span = max(1, f1 - f0)
            for f in range(f0, min(f1, total_frames)):
                t = (f - f0) / float(span)
                per_frame[f] = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
                per_frame_pairs[f] = pair
        else:
            for f in range(f0, min(f1, total_frames)):
                per_frame[f] = (x0, y0)
                per_frame_pairs[f] = pair

    return per_frame, per_frame_pairs, len(shot_bounds), speaker_cuts


def _compose_blurred_bg(frame, crop_w: int, crop_h: int):
    """Create a dimmed, heavily blurred vertical background matching crop_w x crop_h."""
    import cv2  # type: ignore

    src_h, src_w = frame.shape[:2]
    scale = max(crop_w / float(src_w), crop_h / float(src_h))
    rw = max(crop_w, int(round(src_w * scale)))
    rh = max(crop_h, int(round(src_h * scale)))
    resized = cv2.resize(frame, (rw, rh), interpolation=cv2.INTER_LINEAR)
    x0 = (rw - crop_w) // 2
    y0 = (rh - crop_h) // 2
    bg = resized[y0:y0 + crop_h, x0:x0 + crop_w]
    small_bg = cv2.resize(bg, (max(16, crop_w // 6), max(16, crop_h // 6)), interpolation=cv2.INTER_AREA)
    small_bg = cv2.GaussianBlur(small_bg, (15, 15), 0)
    bg = cv2.resize(small_bg, (crop_w, crop_h), interpolation=cv2.INTER_LINEAR)
    return (bg * 0.52).astype(frame.dtype)


def _compose_frame_layout(
    frame,
    crop_w: int,
    crop_h: int,
    center: Tuple[float, float],
    pair: Optional[Tuple[Tuple[float, float], Tuple[float, float]]],
    layout_mode: str,
):
    """Compose output frame according to layout_mode: auto | fit_blur | crop_1_1_blur | split | gameplay."""
    import cv2  # type: ignore

    src_h, src_w = frame.shape[:2]
    cx, cy = center
    mode = (layout_mode or "auto").strip().lower()

    if mode == "fit_blur":
        canvas = _compose_blurred_bg(frame, crop_w, crop_h)
        fg_w = crop_w
        fg_h = min(crop_h, max(2, int(round(src_h * (fg_w / float(src_w))))))
        fg = cv2.resize(frame, (fg_w, fg_h), interpolation=cv2.INTER_AREA)
        y0 = (crop_h - fg_h) // 2
        canvas[y0:y0 + fg_h, 0:fg_w] = fg
        return canvas

    if mode == "crop_1_1_blur":
        canvas = _compose_blurred_bg(frame, crop_w, crop_h)
        sq_src = min(src_w, src_h)
        sx0 = max(0, min(src_w - sq_src, int(round(cx - sq_src / 2.0))))
        sy0 = max(0, min(src_h - sq_src, int(round(cy - sq_src * 0.40))))
        sq_crop = frame[sy0:sy0 + sq_src, sx0:sx0 + sq_src]
        fg_size = min(crop_w, crop_h)
        fg = cv2.resize(sq_crop, (fg_size, fg_size), interpolation=cv2.INTER_AREA)
        x0 = (crop_w - fg_size) // 2
        y0 = (crop_h - fg_size) // 2
        canvas[y0:y0 + fg_size, x0:x0 + fg_size] = fg
        return canvas

    if mode == "gameplay":
        # Top 36%: zoomed Facecam / streamer webcam around detected face (cx, cy).
        # Bottom 64%: crisp center-framed Gameplay / main screen action.
        top_h = max(2, int(round(crop_h * 0.36)))
        bot_h = max(2, crop_h - top_h)

        # Detect if speaker is in a corner webcam overlay (typical streamer layout)
        is_corner_cam = (cx < src_w * 0.32 or cx > src_w * 0.68)
        cam_ratio = crop_w / float(top_h)
        cam_h = max(2, int(round(src_h * (0.38 if is_corner_cam else 0.56))))
        cam_w = int(round(cam_h * cam_ratio))
        if cam_w > src_w:
            cam_w = src_w
            cam_h = max(2, int(round(cam_w / cam_ratio)))
        cam_w = max(2, min(src_w, cam_w))
        cam_h = max(2, min(src_h, cam_h))
        cam_x0 = max(0, min(src_w - cam_w, int(round(cx - cam_w / 2.0))))
        cam_y0 = max(0, min(src_h - cam_h, int(round(cy - cam_h * 0.42))))
        top_panel = cv2.resize(
            frame[cam_y0:cam_y0 + cam_h, cam_x0:cam_x0 + cam_w],
            (crop_w, top_h),
            interpolation=cv2.INTER_AREA,
        )

        # Bottom gameplay panel: clean full-height center slice of the main game screen
        game_ratio = crop_w / float(bot_h)
        game_h = src_h
        game_w = int(round(game_h * game_ratio))
        if game_w > src_w:
            game_w = src_w
            game_h = max(2, int(round(game_w / game_ratio)))
        game_w = max(2, min(src_w, game_w))
        game_h = max(2, min(src_h, game_h))
        game_x0 = max(0, (src_w - game_w) // 2)
        game_y0 = max(0, (src_h - game_h) // 2)
        bot_panel = cv2.resize(
            frame[game_y0:game_y0 + game_h, game_x0:game_x0 + game_w],
            (crop_w, bot_h),
            interpolation=cv2.INTER_AREA,
        )

        canvas = frame[:crop_h, :crop_w].copy()
        canvas[:top_h, :] = top_panel
        canvas[top_h:, :] = bot_panel
        # Clean dark cinema divider + subtle teal accent line
        canvas[max(0, top_h - 2):min(crop_h, top_h + 2), :] = (24, 18, 12)
        canvas[top_h:min(crop_h, top_h + 1), :] = (166, 184, 20)  # BGR teal accent
        return canvas

    if mode == "split":
        if pair is not None:
            (lx, ly), (rx, ry) = pair
        else:
            # Always keep split layout active even if only 1 face is visible momentarily
            lx, ly = src_w * 0.28, cy
            rx, ry = src_w * 0.72, cy
        half_h = crop_h // 2
        bot_h = crop_h - half_h
        sub_ratio = crop_w / float(max(1, half_h))
        sub_h = src_h
        sub_w = int(round(sub_h * sub_ratio))
        if sub_w > src_w:
            sub_w = src_w
            sub_h = int(round(sub_w / sub_ratio))
        sub_w = max(2, min(src_w, sub_w))
        sub_h = max(2, min(src_h, sub_h))

        def _panel(px: float, py: float, target_h: int):
            px0 = max(0, min(src_w - sub_w, int(round(px - sub_w / 2.0))))
            py0 = max(0, min(src_h - sub_h, int(round(py - sub_h * 0.36))))
            return cv2.resize(
                frame[py0:py0 + sub_h, px0:px0 + sub_w],
                (crop_w, target_h),
                interpolation=cv2.INTER_AREA,
            )

        canvas = frame[:crop_h, :crop_w].copy()
        canvas[:half_h, :] = _panel(lx, ly, half_h)
        canvas[half_h:, :] = _panel(rx, ry, bot_h)
        canvas[max(0, half_h - 1):min(crop_h, half_h + 1), :] = 18
        return canvas

    # Default 'auto': active-speaker vertical crop
    x0 = max(0, min(src_w - crop_w, int(round(cx - crop_w / 2.0))))
    y0 = max(0, min(src_h - crop_h, int(round(cy - crop_h * 0.36))))
    return frame[y0:y0 + crop_h, x0:x0 + crop_w].copy()


def _reframe_active_speaker(
    in_path: str,
    out_path: str,
    aspect_ratio: str,
    model_path: str,
    subtitle_cues: Optional[List[Dict]] = None,
    opening_title: Optional[str] = None,
    title_duration: float = 3.0,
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
) -> str:
    """Two-pass YuNet active-speaker crop (+ layout, subtitles, title, watermark & CTA)."""
    import cv2  # type: ignore

    in_path = os.path.abspath(os.path.expanduser(in_path))
    out_path = os.path.abspath(os.path.expanduser(out_path))

    cap = cv2.VideoCapture(in_path)
    if not cap.isOpened():
        raise RuntimeError(f"could not open {in_path}")

    src_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    src_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_est = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()

    target_ratio = _ratio(aspect_ratio)
    if target_ratio < src_w / float(src_h):
        crop_h = src_h
        crop_w = int(crop_h * target_ratio)
    else:
        crop_w = src_w
        crop_h = int(crop_w / target_ratio)
    crop_w = max(2, crop_w - (crop_w % 2))
    crop_h = max(2, crop_h - (crop_h % 2))

    # Pass 1: plan active-speaker trajectory (skip face scan only if fit_blur).
    if (layout_mode or "auto").strip().lower() == "fit_blur":
        n_frames = max(1, total_est)
        centers = [(src_w / 2.0, src_h / 2.0)] * n_frames
        pairs: List[Optional[Tuple[Tuple[float, float], Tuple[float, float]]]] = [None] * n_frames
        num_shots, speaker_cuts = 1, 0
    else:
        centers, pairs, num_shots, speaker_cuts = _analyze_active_speaker_trajectory(
            in_path, model_path, src_w, src_h, fps
        )
        if not centers:
            raise RuntimeError(f"no readable frames in {in_path}")

    clip_duration = len(centers) / max(fps, 1.0)

    sub_renderer: Optional[SubtitleOverlayRenderer] = None
    if subtitle_cues:
        try:
            sub_renderer = SubtitleOverlayRenderer(
                crop_w,
                crop_h,
                subtitle_cues,
                style=subtitle_style,
                highlight_color=subtitle_color,
                size=subtitle_size,
                position=subtitle_position,
            )
        except ImportError:
            print("[clip/local] Pillow not installed; skipping burned-in subtitles", flush=True)

    title_renderer: Optional[TitleOverlayRenderer] = None
    if opening_title and title_duration > 0:
        try:
            title_renderer = TitleOverlayRenderer(
                crop_w,
                crop_h,
                opening_title,
                duration=title_duration,
                style=title_style,
                accent_color=title_color,
                size=title_size,
            )
        except ImportError:
            print("[clip/local] Pillow not installed; skipping opening title", flush=True)

    watermark_renderer: Optional[WatermarkOverlayRenderer] = None
    if (watermark_text or "").strip():
        try:
            watermark_renderer = WatermarkOverlayRenderer(crop_w, crop_h, watermark_text.strip())
        except ImportError:
            pass

    cta_renderer: Optional[CTAOverlayRenderer] = None
    if cta_enabled:
        try:
            cta_renderer = CTAOverlayRenderer(crop_w, crop_h, clip_duration, text=cta_text)
        except ImportError:
            pass

    print(
        f"[clip/local] plan layout={layout_mode} frames={len(centers)} "
        f"shots={num_shots} speaker_cuts={speaker_cuts}"
        + (f" sub={subtitle_style}({len(subtitle_cues)})" if sub_renderer and subtitle_cues else "")
        + (f" title={title_style}({title_duration:.1f}s)" if title_renderer else ""),
        flush=True,
    )

    # Pass 2: stream composed BGR24 frames straight to ffmpeg (no .silent.mp4 temp file).
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "bgr24",
        "-s", f"{crop_w}x{crop_h}",
        "-r", f"{fps:.6f}",
        "-i", "-",
        "-i", in_path,
        "-map", "0:v:0", "-map", "1:a:0?",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-c:a", "copy",
        "-movflags", "+faststart",
        "-shortest",
        out_path,
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    cap = cv2.VideoCapture(in_path)
    frame_idx = 0
    try:
        while True:
            ret, frame = cap.read()
            if not ret:
                break
            c_idx = min(frame_idx, len(centers) - 1)
            cropped = _compose_frame_layout(
                frame,
                crop_w,
                crop_h,
                centers[c_idx],
                pairs[c_idx],
                layout_mode,
            )
            t_sec = frame_idx / fps
            if watermark_renderer is not None:
                watermark_renderer.render_onto(cropped)
            if title_renderer is not None:
                title_renderer.render_onto(cropped, t_sec)
            if sub_renderer is not None:
                sub_renderer.render_onto(cropped, t_sec)
            if cta_renderer is not None:
                cta_renderer.render_onto(cropped, t_sec)
            proc.stdin.write(cropped.tobytes())
            frame_idx += 1
    finally:
        cap.release()
        proc.stdin.close()
        ret_code = proc.wait()

    if ret_code != 0:
        raise RuntimeError(f"ffmpeg failed while encoding {out_path} (exit {ret_code})")
    return out_path


def crop_clip_local(
    source_path: str,
    start_time: float,
    end_time: float,
    aspect_ratio: str,
    out_path: str,
    transcript_segments: Optional[List[Dict]] = None,
    burn_subtitles: bool = True,
    opening_title: Optional[str] = None,
    title_duration: float = 3.0,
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
) -> str:
    """Cut + active-speaker reframe (+ layout, subtitles & opening title) one highlight."""
    subtitle_cues: Optional[List[Dict]] = None
    if burn_subtitles and transcript_segments:
        is_punchy = (subtitle_style or "").lower() in ("kinetik", "hormozi")
        max_words = 3 if is_punchy else 5
        max_chars = 24 if is_punchy else 34
        subtitle_cues = build_clip_subtitle_cues(
            transcript_segments,
            start_time,
            end_time,
            max_words_per_cue=max_words,
            max_chars_per_cue=max_chars,
        )
        if subtitle_cues:
            srt_path = str(Path(out_path).with_suffix(".srt"))
            write_clip_srt(subtitle_cues, srt_path)

    try:
        import cv2  # type: ignore
        has_yunet = hasattr(cv2, "FaceDetectorYN")
    except ImportError:
        has_yunet = False

    model_path = _ensure_yunet_model() if has_yunet else None
    if not model_path and (layout_mode or "auto").lower() != "fit_blur":
        print(
            "[clip/local] YuNet face detector unavailable; falling back to ffmpeg center crop",
            flush=True,
        )
        return _crop_center_ffmpeg(source_path, start_time, end_time, aspect_ratio, out_path)

    cut_path = out_path + ".cut.mp4"
    try:
        _cut_subclip(source_path, start_time, end_time, cut_path)
        _reframe_active_speaker(
            cut_path,
            out_path,
            aspect_ratio,
            model_path or "",
            subtitle_cues=subtitle_cues,
            opening_title=opening_title,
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
        )
    finally:
        if os.path.exists(cut_path):
            os.remove(cut_path)
    return out_path


def crop_highlights_local(
    source_path: str,
    highlights: List[Dict],
    aspect_ratio: str = "9:16",
    out_dir: Optional[str] = None,
    transcript_segments: Optional[List[Dict]] = None,
    burn_subtitles: bool = True,
    show_opening_title: bool = True,
    title_duration: float = 3.0,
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
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
) -> List[Dict]:
    out_dir = os.path.abspath(os.path.expanduser(out_dir or LOCAL_OUTPUT_DIR))
    os.makedirs(out_dir, exist_ok=True)
    results: List[Dict] = []
    for i, h in enumerate(highlights, 1):
        out_path = os.path.join(out_dir, f"short_{i:02d}.mp4")
        title_text = str(h.get("title") or "").strip()
        print(f"[clip/local] {i}/{len(highlights)}: {title_text or '(untitled)'}", flush=True)
        if progress_cb:
            progress_cb(i, len(highlights), title_text or f"Klip #{i}")
        try:
            crop_clip_local(
                source_path,
                float(h["start_time"]),
                float(h["end_time"]),
                aspect_ratio,
                out_path,
                transcript_segments=transcript_segments,
                burn_subtitles=burn_subtitles,
                opening_title=title_text if show_opening_title else None,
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
            )
            srt_path = str(Path(out_path).with_suffix(".srt"))
            entry = {**h, "clip_url": out_path}
            if burn_subtitles and os.path.exists(srt_path):
                entry["subtitle_path"] = srt_path
            results.append(entry)
        except Exception as e:
            print(f"[clip/local] {i} failed: {e}", flush=True)
            results.append({**h, "clip_url": None, "error": str(e)})
    return results
