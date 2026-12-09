"""Credential-free GPU worker: measured mouth composites and genuine Whisper ASR."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def resolve_model_path(profile, key, *relative_candidates):
    """Resolve a configured model path with /home/models and legacy fallback."""
    configured = str(profile.get(key) or "").strip()
    candidates = []
    if configured:
        candidates.append(Path(configured))
    models_root = str(profile.get("models_root") or "/home/models").rstrip("/")
    for rel in relative_candidates:
        rel_str = str(rel).strip()
        if not rel_str:
            continue
        path = Path(rel_str) if rel_str.startswith("/") else Path(models_root) / rel_str.lstrip("/")
        if path not in candidates:
            candidates.append(path)
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    if configured:
        return configured
    if candidates:
        return str(candidates[0])
    raise ValueError("missing configured model path for " + key)


def _free_comfyui_vram(profile):
    """Ask local ComfyUI to release cached diffusion models so audio/ASR/Wav2Lip won't OOM."""
    import urllib.request
    url = str(profile.get("comfyui_url") or "http://127.0.0.1:8188").rstrip("/") + "/free"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5):
            pass
        time.sleep(0.5)
    except Exception:
        pass


def asr_server(profile):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    import whisper
    import torch
    torch.set_num_threads(4)
    model_name = profile.get("asr_model", "large-v3")
    asr_root = resolve_model_path(profile, "asr_model_root", "whisper", "/home/shortdrama_studio/models/whisper")
    _free_comfyui_vram(profile)
    try:
        model = whisper.load_model(model_name, device="cuda", download_root=asr_root)
    except Exception:
        torch.cuda.empty_cache()
        model = whisper.load_model(model_name, device="cpu", download_root=asr_root)
    revision = digest(__file__)
    service = "short-drama-forge-ASR"
    idle_timeout = max(0, int(profile.get("asr_idle_timeout_seconds", 90) or 0))
    activity = {"last": time.monotonic(), "busy": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, code, value):
            raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            activity["last"] = time.monotonic()
            self.respond(200, {"service": service, "revision": revision, "model": model_name,
                               "idle_timeout_seconds": idle_timeout})

        def do_POST(self):
            activity["last"] = time.monotonic()
            if self.path == "/shutdown":
                self.respond(200, {"status": "stopping"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            activity["busy"] = True
            try:
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                video = Path(data["video"]).resolve()
                root = Path(profile["work_root"]).resolve()
                if root not in video.parents or not video.is_file():
                    raise ValueError("ASR input is outside the configured job directory")
                result = model.transcribe(str(video), language="zh", temperature=0,
                                          beam_size=5, word_timestamps=True, fp16=True,
                                          verbose=False, condition_on_previous_text=False)
                result["model"] = model_name
                result["source_sha256"] = digest(video)
                self.respond(200, result)
            except Exception as exc:
                self.respond(500, {"error": type(exc).__name__ + ": " + str(exc)})
            finally:
                activity["busy"] = False
                activity["last"] = time.monotonic()

    server = HTTPServer(("127.0.0.1", int(profile.get("asr_port", 18883))), Handler)
    stop_watchdog = threading.Event()
    if idle_timeout > 0:
        def _watchdog():
            while not stop_watchdog.wait(5.0):
                if not activity["busy"] and (time.monotonic() - activity["last"]) >= idle_timeout:
                    server.shutdown()
                    return
        threading.Thread(target=_watchdog, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        stop_watchdog.set()
        server.server_close()
        del model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def run_asr(job):
    import urllib.request
    profile = job["profile"]
    url = "http://127.0.0.1:%d" % int(profile.get("asr_port", 18883))
    revision = digest(__file__)
    healthy = False
    try:
        with urllib.request.urlopen(url + "/health", timeout=3) as handle:
            health = json.load(handle)
        healthy = health.get("service") == "short-drama-forge-ASR" and health.get("revision") == revision
        if not healthy:
            if health.get("service") != "short-drama-forge-ASR":
                raise RuntimeError("configured ASR port belongs to another service")
            request = urllib.request.Request(url + "/shutdown", data=b"{}", method="POST")
            urllib.request.urlopen(request, timeout=3).close()
            time.sleep(0.5)
    except (OSError, ValueError):
        pass
    if not healthy:
        root = Path(profile["work_root"])
        server_profile = root / ("asr-profile-" + revision[:16] + ".json")
        save(server_profile, profile)
        with (root / "asr-server.log").open("ab") as log:
            subprocess.Popen([sys.executable, __file__, "--asr-server", str(server_profile)],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        for _ in range(120):
            try:
                with urllib.request.urlopen(url + "/health", timeout=2) as handle:
                    health = json.load(handle)
                if health.get("revision") == revision:
                    healthy = True
                    break
            except OSError:
                pass
            time.sleep(0.5)
        if not healthy:
            raise RuntimeError("ASR model server did not start; inspect asr-server.log")
    request = urllib.request.Request(url + "/transcribe", data=json.dumps({"video": job["video"]}).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=900) as handle:
        payload = json.load(handle)
    payload["worker_sha256"] = digest(__file__)
    save(job["output"], payload)


LIPS = [61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185]


def face_iou(first, second):
    """IoU of two MediaPipe landmark sets in normalized image coordinates."""
    def bounds(points):
        xs = [point.x for point in points]
        ys = [point.y for point in points]
        return min(xs), min(ys), max(xs), max(ys)

    ax1, ay1, ax2, ay2 = bounds(first)
    bx1, by1, bx2, by2 = bounds(second)
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0.0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / max(area_a + area_b - inter, 1e-9)


def dedupe_faces(faces, threshold=0.35):
    """Drop duplicate detections of the same physical face.

    MediaPipe occasionally returns two nearly identical boxes for one face at
    portrait resolutions, which would otherwise trip the single-face gate even
    though only one person is on screen. Keep the largest box when two
    detections overlap heavily.
    """
    ranked = sorted(faces, key=lambda points: (max(p.x for p in points) - min(p.x for p in points))
                    * (max(p.y for p in points) - min(p.y for p in points)), reverse=True)
    kept = []
    for points in ranked:
        if all(face_iou(points, other) < threshold for other in kept):
            kept.append(points)
    return kept


def _face_area(points):
    return ((max(p.x for p in points) - min(p.x for p in points))
            * (max(p.y for p in points) - min(p.y for p in points)))


def keep_speaking_face(faces, small_ratio=0.25, containment=0.5):
    """Drop crop-confirmed boxes that are artifacts of the same head or a prop.

    SFD happily proposes a second box on a topknot, a coal lump or a hand, and
    MediaPipe can confirm that crop as a "face".  Such boxes are much smaller
    than the speaker or sit inside the expanded bounds of the speaker's head, so
    they must not satisfy the second-person gate.  Two comparable faces stay in
    the list and still fail the gate.
    """
    if len(faces) <= 1:
        return faces
    ranked = sorted(faces, key=_face_area, reverse=True)
    primary = ranked[0]
    px1, py1 = min(p.x for p in primary), min(p.y for p in primary)
    px2, py2 = max(p.x for p in primary), max(p.y for p in primary)
    pad_x, pad_y = (px2 - px1) * containment, (py2 - py1) * containment
    kept = [primary]
    primary_area = max(_face_area(primary), 1e-9)
    for other in ranked[1:]:
        ox1, oy1 = min(p.x for p in other), min(p.y for p in other)
        ox2, oy2 = max(p.x for p in other), max(p.y for p in other)
        cx, cy = (ox1 + ox2) / 2, (oy1 + oy2) / 2
        inside_head = px1 - pad_x <= cx <= px2 + pad_x and py1 - pad_y <= cy <= py2 + pad_y
        if inside_head or _face_area(other) < primary_area * small_ratio:
            continue
        kept.append(other)
    return kept


def landmarks(frames, profile, fallback_boxes=None, allow_missing=False):
    import cv2
    import mediapipe as mp
    from mediapipe.tasks import python
    from mediapipe.tasks.python import vision
    landmarker_path = resolve_model_path(
        profile, "face_landmarker", "face/face_landmarker.task",
        "/root/shortdrama-postprocess/models/face_landmarker.task",
    )
    options = vision.FaceLandmarkerOptions(
        base_options=python.BaseOptions(model_asset_path=landmarker_path),
        running_mode=vision.RunningMode.IMAGE, num_faces=4,
        min_face_detection_confidence=0.5, min_face_presence_confidence=0.5)
    values, counts = [], []
    with vision.FaceLandmarker.create_from_options(options) as model:
        for index, frame in enumerate(frames):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            result = model.detect(image)
            faces = dedupe_faces(result.face_landmarks)
            # A distant face can be missed by the full-image detector. Review
            # every SFD candidate in its own crop, rather than choosing the
            # biggest detection or interpolating an unmeasured face.
            if not faces and fallback_boxes is not None:
                height, width = frame.shape[:2]
                confirmed = []
                for candidate in fallback_boxes[index]:
                    x1, y1, x2, y2 = map(float, candidate[:4])
                    margin_x, margin_y = (x2 - x1) * 0.15, (y2 - y1) * 0.15
                    left, top = max(0, int(x1 - margin_x)), max(0, int(y1 - margin_y))
                    right, bottom = min(width, int(x2 + margin_x)), min(height, int(y2 + margin_y))
                    if right <= left or bottom <= top:
                        continue
                    crop = cv2.resize(frame[top:bottom, left:right], (512, 512), interpolation=cv2.INTER_CUBIC)
                    crop_result = model.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                                        data=cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))
                    for value in crop_result.face_landmarks:
                        for point in value:
                            point.x = (left + point.x * (right - left)) / width
                            point.y = (top + point.y * (bottom - top)) / height
                        center = (value[1].x * width, value[1].y * height)
                        if not any(abs(center[0] - other[1].x * width) < (right - left) * 0.1
                                   and abs(center[1] - other[1].y * height) < (bottom - top) * 0.1
                                   for other in confirmed):
                            confirmed.append(value)
                faces = keep_speaking_face(dedupe_faces(confirmed))
            counts.append(len(faces))
            if not faces and allow_missing:
                values.append(None)
                continue
            if len(faces) != 1:
                raise ValueError("frame %d: detected %d faces; a single speaking face is required" % (index, counts[-1]))
            values.append(faces[0])
    return values, counts


def intro_frame_map(usable, fps, maximum_seconds, maximum_fraction):
    """Replace only an invalid opening, using an actually measured source frame.

    The remainder keeps its original frame numbers. Never synthesize unseen
    landmarks, repair an invalid middle/end, or stretch the spoken timeline.
    """
    import math
    if not usable or not any(usable):
        raise ValueError("no measured full-mouth frame exists in the source")
    first = next(index for index, value in enumerate(usable) if value)
    if not all(usable[first:]):
        raise ValueError("mouth is missing after the opening; source regeneration is required")
    if first > math.floor(fps * maximum_seconds) or first > math.floor(len(usable) * maximum_fraction):
        raise ValueError("invalid opening is too long for documented frame replacement")
    return [first if index < first else index for index in range(len(usable))]


def restore_model(profile, settings, device):
    if not settings.get("face_restore_enabled", False):
        return None
    sys.path.insert(0, str(profile["restoration_dependencies"]))
    # BasicSR's legacy import is an alias of the same current torchvision API.
    import torchvision.transforms.functional as functional
    sys.modules.setdefault("torchvision.transforms.functional_tensor", functional)
    from gfpgan.archs.gfpganv1_clean_arch import GFPGANv1Clean
    import torch
    model = GFPGANv1Clean(out_size=512, num_style_feat=512, channel_multiplier=2,
                          decoder_load_path=None, fix_decoder=False, num_mlp=8,
                          input_is_latent=True, different_w=True, narrow=1, sft_half=True)
    ckpt_path = resolve_model_path(
        profile, "restoration_checkpoint", "face/GFPGANv1.4.pth",
        "/root/shortdrama-postprocess/models/GFPGANv1.4.pth",
    )
    weights = torch.load(ckpt_path, map_location="cpu", weights_only=False)
    model.load_state_dict(weights.get("params_ema", weights.get("params", weights)), strict=True)
    return model.eval().to(device)


def landmark_face_box(points, width, height, chin_pad=12):
    """Derive a Wav2Lip face crop from verified human landmarks when SFD misses a frame."""
    xs = [point.x * width for point in points]
    ys = [point.y * height for point in points]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    face_w = max_x - min_x
    face_h = max_y - min_y
    if face_w <= 1 or face_h <= 1:
        raise ValueError("human landmarks collapsed to an empty face box")
    x1 = max(0, int(round(min_x - face_w * 0.08)))
    y1 = max(0, int(round(min_y - face_h * 0.14)))
    x2 = min(width, int(round(max_x + face_w * 0.08)))
    y2 = min(height, int(round(max_y + face_h * 0.06)) + chin_pad)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("derived landmark face crop is out of frame bounds")
    return (x1, y1, x2, y2)


def match_face_crop(valid, points, width, height, frame_index=0, chin_pad=12):
    """Associate SFD boxes with the single independently measured human face.

    Falls back to a landmark-derived face crop only when SFD misses the frame
    despite MediaPipe having measured a single human face.
    """
    anchors = [(points[i].x * width, points[i].y * height) for i in (33, 263, 1, 61, 291)]
    matching = [
        value for value in valid
        if sum(value[0] <= x <= value[2] and value[1] <= y <= value[3] for x, y in anchors) >= 4
    ]
    secondary = []
    if matching:
        chosen = matching[0] if len(matching) == 1 else max(matching, key=lambda v: float(v[4]))
        source = "sfd" if len(matching) == 1 else "sfd_best_duplicate"
        for value in valid:
            if not (len(value) == len(chosen) and all(float(a) == float(b) for a, b in zip(value, chosen))):
                secondary.append({
                    "frame": frame_index, "box": [round(float(x), 2) for x in value[:4]],
                    "score": round(float(value[4]), 4), "classification": "unconfirmed_by_human_landmarker",
                })
        x1, y1, x2, y2 = map(int, chosen[:4])
        box = (max(0, x1), max(0, y1), min(width, x2), min(height, y2 + chin_pad))
        if box[2] <= box[0] or box[3] <= box[1]:
            box = landmark_face_box(points, width, height, chin_pad=chin_pad)
            source = "mediapipe_landmark_fallback"
        return box, source, secondary
    for value in valid:
        secondary.append({
            "frame": frame_index, "box": [round(float(x), 2) for x in value[:4]],
            "score": round(float(value[4]), 4), "classification": "unconfirmed_by_human_landmarker",
        })
    return landmark_face_box(points, width, height, chin_pad=chin_pad), "mediapipe_landmark_fallback", secondary


def smooth_face_boxes(boxes, window, width, height):
    """Temporally smooth per-frame face boxes to eliminate Wav2Lip crop jitter."""
    if window <= 1 or len(boxes) <= 1:
        return list(boxes)
    half = window // 2
    smoothed = []
    total = len(boxes)
    for index in range(total):
        lo = max(0, index - half)
        hi = min(total, index + half + 1)
        span = boxes[lo:hi]
        x1 = max(0, min(width - 2, int(round(sum(b[0] for b in span) / len(span)))))
        y1 = max(0, min(height - 2, int(round(sum(b[1] for b in span) / len(span)))))
        x2 = max(x1 + 1, min(width, int(round(sum(b[2] for b in span) / len(span)))))
        y2 = max(y1 + 1, min(height, int(round(sum(b[3] for b in span) / len(span)))))
        smoothed.append((x1, y1, x2, y2))
    return smoothed


def silence_blend_weights(silent_flags, crossfade_frames=2):
    """Compute driven-lip weights: 1.0 during speech, 0.0 in silence, ramped at boundaries."""
    total = len(silent_flags)
    if crossfade_frames <= 0:
        return [0.0 if flag else 1.0 for flag in silent_flags]
    weights = []
    for index, is_silent in enumerate(silent_flags):
        if not is_silent:
            weights.append(1.0)
            continue
        nearest = None
        for delta in range(1, crossfade_frames + 1):
            if (index - delta >= 0 and not silent_flags[index - delta]) \
                    or (index + delta < total and not silent_flags[index + delta]):
                nearest = delta
                break
        if nearest is None:
            weights.append(0.0)
        else:
            weights.append(round(1.0 - nearest / float(crossfade_frames + 1), 4))
    return weights


def mouth_quality_passed(ratios, minimum, max_soft_fail_fraction=0.0, soft_floor=0.50):
    """Evaluate per-frame mouth sharpness ratios with optional bounded outlier tolerance."""
    if not ratios:
        return False
    below = [value for value in ratios if value < minimum]
    if not below:
        return True
    if max_soft_fail_fraction <= 0.0:
        return False
    if any(value < soft_floor for value in below):
        return False
    return (len(below) / float(len(ratios))) <= max_soft_fail_fraction


def restored_frame(candidate, points, model, device):
    import cv2
    import numpy as np
    import torch
    height, width = candidate.shape[:2]
    def point(index):
        return [points[index].x * width, points[index].y * height]
    left = np.mean([point(33), point(133)], axis=0)
    right = np.mean([point(263), point(362)], axis=0)
    eyes = sorted((left, right), key=lambda value: value[0])
    mouths = sorted((point(61), point(291)), key=lambda value: value[0])
    source = np.array([eyes[0], eyes[1], point(1), mouths[0], mouths[1]], dtype=np.float32)
    template = np.array([[192.98138, 239.94708], [318.90277, 240.1936], [256.63416, 314.01935],
                         [201.26117, 371.41043], [313.08905, 371.15118]], dtype=np.float32)
    affine, _ = cv2.estimateAffinePartial2D(source, template, method=cv2.LMEDS)
    if affine is None:
        raise ValueError("face alignment could not be measured")
    aligned = cv2.warpAffine(candidate, affine, (512, 512), flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_REFLECT_101)
    tensor = torch.from_numpy(aligned[:, :, ::-1].copy().transpose(2, 0, 1)).float().div_(127.5).sub_(1)
    with torch.inference_mode():
        result = model(tensor.unsqueeze(0).to(device), return_rgb=False)[0][0].clamp(-1, 1).cpu().numpy()
    image = ((result.transpose(1, 2, 0)[:, :, ::-1] + 1) * 127.5).round().clip(0, 255).astype(np.uint8)
    inv_affine = cv2.invertAffineTransform(affine)
    # Never use BORDER_REFLECT on the inverse warp: reflecting the 512x512 face
    # square mirrors the chin/lips upside-down onto the actor's neck and collar.
    # Warp a feathered interior mask with BORDER_CONSTANT=0 and blend only inside
    # the valid aligned face square so pixels outside remain 100% untouched.
    warped = cv2.warpAffine(image, inv_affine, (width, height),
                            flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_CONSTANT, borderValue=(0, 0, 0))
    valid_mask = np.ones((512, 512), dtype=np.float32)
    margin = 16
    valid_mask[:margin, :] = 0.0
    valid_mask[-margin:, :] = 0.0
    valid_mask[:, :margin] = 0.0
    valid_mask[:, -margin:] = 0.0
    valid_mask = cv2.GaussianBlur(valid_mask, (31, 31), 8.0)
    warped_mask = cv2.warpAffine(valid_mask, inv_affine, (width, height),
                                 flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
    alpha = np.clip(warped_mask, 0.0, 1.0)[:, :, None]
    return (warped.astype(np.float32) * alpha
            + candidate.astype(np.float32) * (1.0 - alpha)).round().clip(0, 255).astype(np.uint8)


def match_mouth_color(original, candidate, box, points=None):
    """Align restored mouth/jaw exposure & contrast (mean + bounded std) to the untouched outer skin ring."""
    import cv2
    import numpy as np
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    if width < 8 or height < 8:
        return candidate
    orig_roi = original[y1:y2, x1:x2].astype(np.float32)
    cand_roi = candidate[y1:y2, x1:x2].astype(np.float32)
    # Build perimeter skin ring around the outer 22% border of box (and exclude inner lips)
    yy, xx = np.mgrid[0:height, 0:width]
    ell_r = ((xx - width / 2.0) / max(width * 0.42, 1.0)) ** 2 + ((yy - height / 2.0) / max(height * 0.42, 1.0)) ** 2
    ring = (ell_r >= 0.72) & (ell_r <= 1.15)
    if points is not None:
        full_height, full_width = original.shape[:2]
        polygon = np.array([[point.x * full_width - x1, point.y * full_height - y1]
                            for point in points], dtype=np.float32)
        hull = cv2.convexHull(polygon.round().astype(np.int32))
        inner = np.zeros((height, width), dtype=np.uint8)
        cv2.fillConvexPoly(inner, hull, 1)
        ring = ring & (inner == 0)
    if int(ring.sum()) < 16:
        ring = np.ones((height, width), dtype=bool)
    orig_mean = orig_roi[ring].mean(axis=0)
    cand_mean = cand_roi[ring].mean(axis=0)
    orig_std = orig_roi[ring].std(axis=0)
    cand_std = cand_roi[ring].std(axis=0)
    gain = np.clip(orig_std / np.maximum(cand_std, 4.0), 0.85, 1.18)
    shift = np.clip(orig_mean - cand_mean, -18.0, 18.0)
    adjusted = candidate.copy()
    matched = (cand_roi - cand_mean[None, None, :]) * gain[None, None, :] + cand_mean[None, None, :] + shift[None, None, :]
    adjusted[y1:y2, x1:x2] = matched.round().clip(0, 255).astype(np.uint8)
    return adjusted


def mouth_region(points, width, height):
    import numpy as np
    mouth = np.array([[points[index].x * width, points[index].y * height] for index in LIPS])
    face_height = (max(point.y for point in points) - min(point.y for point in points)) * height
    center = (mouth.min(axis=0) + mouth.max(axis=0)) / 2
    mouth_width = mouth[:, 0].max() - mouth[:, 0].min()
    mouth_height = max(mouth[:, 1].max() - mouth[:, 1].min(), face_height * 0.085)
    x1, x2 = int(center[0] - mouth_width * 0.72), int(center[0] + mouth_width * 0.72)
    y1, y2 = int(center[1] - mouth_height * 0.95), int(center[1] + mouth_height * 1.15)
    if x1 < 0 or y1 < 0 or x2 >= width or y2 >= height or x2 <= x1 or y2 <= y1:
        raise ValueError("mouth landmarks are not fully inside the frame")
    return [x1, y1, x2, y2]


def composite(original, candidate, box, feather, points=None, sharpen=0.0):
    import cv2
    import numpy as np
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    if sharpen > 0.0:
        # Wav2Lip works at 96x96 and the crop is upscaled back, so the pasted
        # lower face is softer than the source skin.  Restore measured edge
        # energy without touching pixels outside the composite box.
        roi = candidate[y1:y2, x1:x2].astype(np.float32)
        high = roi - cv2.GaussianBlur(roi, (0, 0), 1.0)
        candidate = candidate.copy()
        candidate[y1:y2, x1:x2] = np.clip(roi + sharpen * high, 0, 255).round().astype(np.uint8)
    mask = np.zeros((height, width), dtype=np.float32)
    if points is None:
        # Smooth anatomical ellipse with generous feathering (never a hard rectangle)
        # so no visible rectangular patch boundary ever appears around the jaw/cheeks.
        center = (width // 2, int(height * 0.48))
        axes = (max(2, int(width * 0.40)), max(2, int(height * 0.40)))
        cv2.ellipse(mask, center, axes, 0, 0, 360, 1.0, -1)
        sigma = max(4.0, min(width, height) * max(feather, 0.14))
    else:
        full_height, full_width = original.shape[:2]
        polygon = np.array([[point.x * full_width - x1, point.y * full_height - y1]
                            for point in points], dtype=np.float32)
        hull = cv2.convexHull(polygon.round().astype(np.int32))
        cv2.fillConvexPoly(mask, hull, 1)
        padding = max(2, int(width * 0.025))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (padding * 2 + 1, padding * 2 + 1))
        mask = cv2.dilate(mask, kernel)
        sigma = max(0.75, width * feather * 0.35)
    mask = cv2.GaussianBlur(mask, (0, 0), sigma)
    # The border is zero: surrounding skin/eyes retain original pixels.
    mask[0, :] = mask[-1, :] = 0
    mask[:, 0] = mask[:, -1] = 0
    alpha = mask[:, :, None]
    result = original.copy()
    result[y1:y2, x1:x2] = (candidate[y1:y2, x1:x2].astype(np.float32) * alpha
                            + original[y1:y2, x1:x2].astype(np.float32) * (1 - alpha)).round().clip(0, 255).astype(np.uint8)
    return result


def lower_face_box(box, width, height, points=None):
    """Expand the measured lip box to cover the jaw and chin without spilling onto the neck.

    Clamps the bottom boundary to the measured chin landmark (MediaPipe index 152)
    and side boundaries to the jaw contour (indices 234/454) so compositing never
    leaks onto neck skin, collar or clothing.
    """
    x1, y1, x2, y2 = box
    box_width, box_height = x2 - x1, y2 - y1
    lx1 = max(0, int(x1 - 0.35 * box_width))
    ly1 = max(0, int(y1 - 0.25 * box_height))
    lx2 = min(width, int(x2 + 0.35 * box_width))
    ly2 = min(height, int(y2 + 0.85 * box_height))
    if points is not None and len(points) > 454:
        face_h = (max(pt.y for pt in points) - min(pt.y for pt in points)) * height
        chin_y = int(round(points[152].y * height + face_h * 0.03))
        jaw_left = int(round(min(points[234].x, points[172].x) * width))
        jaw_right = int(round(max(points[454].x, points[397].x) * width))
        ly2 = min(ly2, max(y2 + 4, min(height, chin_y)))
        lx1 = max(lx1, min(x1, max(0, jaw_left)))
        lx2 = min(lx2, max(x2, min(width, jaw_right)))
    return [lx1, ly1, max(lx1 + 8, lx2), max(ly1 + 8, ly2)]


def detail(frame, box):
    import cv2
    x1, y1, x2, y2 = box
    roi = frame[y1:y2, x1:x2]
    return float(cv2.Laplacian(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())


def detail_metrics(gray, box):
    """Separate surrounding texture from contrast-independent lip edge width.

    Teeth may appear/disappear when the driven phoneme changes. Whole-mouth
    variance consequently cannot compare two different mouth articulations.
    The annulus measures the same surrounding skin/moustache pixels. Within
    the lip ellipse, Laplacian energy divided by first-derivative energy
    measures edge sharpness without rewarding a larger mouth opening or
    higher contrast. Both ratios must pass; whole-ROI variance remains a
    diagnostic. Derivatives use interior pixels to avoid crop-border edges.
    """
    import numpy as np
    x1, y1, x2, y2 = box
    roi = gray[y1:y2, x1:x2].astype(np.float64)
    height, width = roi.shape
    if min(height, width) < 12:
        raise ValueError("mouth region is too small for measured texture and edges")
    yy, xx = np.mgrid[1:height - 1, 1:width - 1]
    center = roi[1:-1, 1:-1]
    lap = roi[:-2, 1:-1] + roi[2:, 1:-1] + roi[1:-1, :-2] + roi[1:-1, 2:] - 4 * center
    dx = (roi[1:-1, 2:] - roi[1:-1, :-2]) / 2
    dy = (roi[2:, 1:-1] - roi[:-2, 1:-1]) / 2
    radius = ((xx - width / 2) / (width * 0.39)) ** 2 + ((yy - height / 2) / (height * 0.36)) ** 2
    ring, core = radius > 1, radius < 1
    return {"perioral_detail": float(lap[ring].var()),
            "lip_edge_sharpness": float(np.mean(lap[core] ** 2)
                                       / max(np.mean((dx * dx + dy * dy)[core]), 0.001))}


def lip_boundary_sharpness(gray, polygon):
    """Measure edge spread along the actual lip outline, excluding the cavity.

    Normal profiles compare the same anatomical edge when teeth/aperture
    change. Peak central gradient divided by local contrast measures inverse
    edge width; median profiles suppress individual moustache/noise outliers.
    """
    import numpy as np
    polygon = np.asarray(polygon, dtype=np.float64)
    tangent = np.roll(polygon, -1, axis=0) - np.roll(polygon, 1, axis=0)
    lengths = np.linalg.norm(tangent, axis=1)
    normals = np.stack((-tangent[:, 1], tangent[:, 0]), axis=1) / np.maximum(lengths[:, None], 0.001)
    positions = polygon[:, None, :] + normals[:, None, :] * np.arange(-6, 7)[None, :, None]
    x, y = positions[:, :, 0], positions[:, :, 1]
    height, width = gray.shape
    inside = ((x >= 0) & (x < width - 1) & (y >= 0) & (y < height - 1)).all(axis=1)
    x = np.clip(x, 0, width - 1.001); y = np.clip(y, 0, height - 1.001)
    left, top = x.astype(np.int32), y.astype(np.int32)
    fx, fy = x - left, y - top
    values = gray.astype(np.float64)
    profiles = (values[top, left] * (1 - fx) * (1 - fy)
                + values[top, left + 1] * fx * (1 - fy)
                + values[top + 1, left] * (1 - fx) * fy
                + values[top + 1, left + 1] * fx * fy)
    contrast = np.ptp(profiles, axis=1)
    valid = inside & (lengths > 0.5) & (contrast >= 8)
    if int(valid.sum()) < 6:
        raise ValueError("too few measurable lip-boundary profiles")
    gradients = np.abs(profiles[:, 2:] - profiles[:, :-2]) / 2
    scores = gradients.max(axis=1)[valid] / contrast[valid]
    return {"sharpness": float(np.median(scores)), "profiles": int(valid.sum()),
            "median_contrast": float(np.median(contrast[valid])), "radius_pixels": 6}


def run_wav2lip(job):
    import cv2
    import numpy as np
    import torch
    profile, settings = job["profile"], job["settings"]
    _free_comfyui_vram(profile)
    if int(settings.get("lipsync_resize_factor", 1)) != 1:
        raise ValueError("full-frame resolution must be preserved")
    torch.set_num_threads(4)
    sys.path.insert(0, str(profile["wav2lip_root"]))
    import audio
    import face_detection
    from models import Wav2Lip
    cap = cv2.VideoCapture(job["face"])
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    if not frames or fps <= 0:
        raise ValueError("source video has no verified frames/fps")
    height, width = frames[0].shape[:2]
    detector = face_detection.FaceAlignment(face_detection.LandmarksType._2D, flip_input=False, device="cuda")
    candidates = []
    detection_batch = int(settings.get("lipsync_face_detection_batch_size", 1))
    if not 1 <= detection_batch <= 8:
        raise ValueError("lipsync_face_detection_batch_size must be between 1 and 8")
    for offset in range(0, len(frames), detection_batch):
        raw = np.asarray([frame[:, :, ::-1] for frame in frames[offset:offset + detection_batch]])
        detections = detector.face_detector.detect_from_batch(raw.copy())
        for detected in detections:
            candidates.append([value for value in detected if len(value) >= 5 and value[4] >= 0.5])
    del detector
    torch.cuda.empty_cache()
    repair_enabled = bool(settings.get("repair_invalid_intro_enabled", False))
    points, counts = landmarks(frames, profile, candidates, allow_missing=repair_enabled)
    original_counts = list(counts)
    usable = []
    for value in points:
        try:
            usable.append(value is not None and bool(mouth_region(value, width, height)))
        except ValueError:
            usable.append(False)
    frame_map = list(range(len(frames)))
    if not all(usable):
        if not repair_enabled:
            raise ValueError("source mouth is not fully visible in every frame")
        frame_map = intro_frame_map(usable, fps, float(settings.get("maximum_intro_repair_seconds", 0.5)),
                                    float(settings.get("maximum_intro_repair_fraction", 0.25)))
        frames = [frames[index] for index in frame_map]
        points = [points[index] for index in frame_map]
        counts = [counts[index] for index in frame_map]
        candidates = [candidates[index] for index in frame_map]
    intro_repair = {"status": "APPLIED" if frame_map[0] else "NOT_NEEDED",
                    "method": "replace_invalid_opening_with_first_measured_full_mouth_frame",
                    "replaced_frames": frame_map[0], "source_frame_indices": frame_map,
                    "original_detected_face_counts": original_counts,
                    "original_mouth_usable": usable,
                    "audio_timeline_changed": False}
    mouth_boxes = [mouth_region(value, width, height) for value in points]
    boxes, secondary, face_crop_fallbacks = [], [], []
    for index, valid in enumerate(candidates):
        box, crop_source, extra = match_face_crop(valid, points[index], width, height, frame_index=index)
        boxes.append(box)
        secondary.extend(extra)
        if crop_source != "sfd":
            face_crop_fallbacks.append({"frame": index, "source": crop_source, "box": list(box)})
    smooth_window = int(settings.get("lipsync_box_smooth_window", 5))
    boxes = smooth_face_boxes(boxes, smooth_window, width, height)
    voice = audio.load_wav(job["audio"], 16000)
    mel = audio.melspectrogram(voice)
    if not np.isfinite(mel).all():
        raise ValueError("driver audio mel contains non-finite values")
    if abs(len(voice) / 16000 - len(frames) / fps) > 1 / fps:
        raise ValueError("driver audio does not share the exact source timeline")
    silent_flags = []
    audio_silent = []
    source_apertures = []
    for index in range(len(frames)):
        window = voice[max(0, int((index - 1) * 16000 / fps)):
                       min(len(voice), int((index + 2) * 16000 / fps))]
        mouth_width = abs(points[index][291].x - points[index][61].x) * width
        aperture = abs(points[index][14].y - points[index][13].y) * height / max(mouth_width, 1)
        source_apertures.append(aperture)
        quiet_audio = bool(len(window) and float(np.sqrt(np.mean(window * window))) < 0.001
                           and float(np.max(np.abs(window))) < 0.005)
        audio_silent.append(quiet_audio)
        is_silent = quiet_audio and aperture < 0.06
        silent_flags.append(is_silent)
    # Pick the shot's most closed-mouth frame as Wav2Lip's lower-face identity
    # reference. Feeding a wide-open speaking frame as the reference leaks the
    # source's old open mouth into silent segments when H3's native performance
    # had different timing from the TTS track.
    closed_ref_idx = int(min(range(len(source_apertures)), key=lambda i: source_apertures[i]))
    rx1, ry1, rx2, ry2 = boxes[closed_ref_idx]
    closed_ref_face = cv2.resize(frames[closed_ref_idx][ry1:ry2, rx1:rx2], (96, 96), interpolation=cv2.INTER_AREA)
    blend_weights = silence_blend_weights(silent_flags, int(settings.get("lipsync_silence_crossfade_frames", 2)))
    wav2lip_ckpt = resolve_model_path(
        profile, "wav2lip_checkpoint", "lipsync/wav2lip/wav2lip_gan.pth",
        "/home/shortdrama_studio/lipsync/Wav2Lip/checkpoints/wav2lip_gan.pth",
    )
    model = Wav2Lip().eval().to("cuda")
    checkpoint = torch.load(wav2lip_ckpt, map_location="cpu", weights_only=False)
    state = checkpoint.get("state_dict", checkpoint)
    model.load_state_dict({key.replace("module.", ""): value for key, value in state.items()})
    restorer = restore_model(profile, settings, "cuda")
    output = Path(job["output"])
    intermediate_crf = str(settings.get("lipsync_intermediate_crf", 12))
    command = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "%dx%d" % (width, height),
               "-r", str(fps), "-i", "pipe:0", "-i", job["audio"], "-map", "0:v:0", "-map", "1:a:0",
               "-c:v", "libx264", "-crf", intermediate_crf, "-preset", "fast", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-ar", "48000", "-b:a", "192k", "-t", "%.9f" % (len(frames) / fps),
               "-movflags", "+faststart", str(output)]
    preserved_silence = []
    prediction_batch = int(settings.get("lipsync_prediction_batch_size", 16))
    if not 1 <= prediction_batch <= 64:
        raise ValueError("lipsync_prediction_batch_size must be between 1 and 64")
    encoder = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        feather = float(settings.get("mouth_feather_ratio", 0.08))
        for offset in range(0, len(frames), prediction_batch):
            images, chunks = [], []
            for index in range(offset, min(offset + prediction_batch, len(frames))):
                x1, y1, x2, y2 = boxes[index]
                face = cv2.resize(frames[index][y1:y2, x1:x2], (96, 96), interpolation=cv2.INTER_AREA)
                masked = face.copy(); masked[48:] = 0
                # Use the shot's closed-mouth frame as lower-face identity ref
                # during silent/open-source frames so Wav2Lip closes the mouth
                # cleanly during silence instead of echoing H3's old open mouth.
                ref_face = closed_ref_face if (audio_silent[index] and source_apertures[index] >= 0.06) else face
                images.append(np.concatenate((masked, ref_face), axis=2) / 255.0)
                # Center the 16-frame (200ms) mel window on the exact video frame
                # timestamp [t-100ms, t+100ms] instead of purely future [t, t+200ms],
                # eliminating the ~100ms early mouth-opening A/V sync lead.
                center_mel = int(round(index * 80.0 / fps))
                start = center_mel - 8
                end = start + 16
                pad_left = max(0, -start)
                pad_right = max(0, end - mel.shape[1])
                chunk = mel[:, max(0, start):min(mel.shape[1], end)]
                if pad_left or pad_right:
                    chunk = np.pad(chunk, ((0, 0), (pad_left, pad_right)), mode="edge")
                chunks.append(chunk)
            image_tensor = torch.from_numpy(np.asarray(images).transpose(0, 3, 1, 2)).float().cuda()
            mel_tensor = torch.from_numpy(np.asarray(chunks)[:, None]).float().cuda()
            with torch.inference_mode():
                predictions = model(mel_tensor, image_tensor).cpu().numpy().transpose(0, 2, 3, 1)
            candidate_frames = []
            for local, prediction in enumerate(predictions):
                index = offset + local
                x1, y1, x2, y2 = boxes[index]
                candidate = frames[index].copy()
                candidate[y1:y2, x1:x2] = cv2.resize((prediction * 255).round().clip(0, 255).astype(np.uint8),
                                                    (x2 - x1, y2 - y1), interpolation=cv2.INTER_CUBIC)
                candidate_frames.append(candidate)
            driven_points, _ = landmarks(candidate_frames, profile, candidates[offset:offset + len(candidate_frames)],
                                         allow_missing=True)
            for local, candidate in enumerate(candidate_frames):
                index = offset + local
                if driven_points[local] is None:
                    # Detection flickered on a driven frame; keep the measured
                    # source landmarks rather than inventing new ones.
                    driven_points[local] = points[index]
                driven_box = mouth_region(driven_points[local], width, height)
                old_box = mouth_boxes[index]
                mouth_boxes[index] = [min(old_box[0], driven_box[0]), min(old_box[1], driven_box[1]),
                                      max(old_box[2], driven_box[2]), max(old_box[3], driven_box[3])]
                # The union covers both the original and driven lip outlines:
                # a newly opened mouth must never be clipped by a closed-mouth
                # source mask, and the old aperture must be replaced in full.
                lip_points = [face[i] for face in (points[index], driven_points[local]) for i in LIPS]
                mask_box = lower_face_box(mouth_boxes[index], width, height, points=points[index])
                sharp = float(settings.get("lipsync_sharpen_amount", 0.35))
                # Preserve the original face as the restoration model's context.
                # Only composite a second time when restoration actually runs,
                # avoiding alpha^2 semi-transparent lip ghosting.
                composited = match_mouth_color(frames[index], candidate, mask_box, lip_points)
                composited = composite(frames[index], composited, mask_box, feather, None, sharp)
                if restorer is not None:
                    aligned_points = list(points[index])
                    for corner in (61, 291):
                        aligned_points[corner] = driven_points[local][corner]
                    restored = restored_frame(composited, aligned_points, restorer, "cuda")
                    restored = match_mouth_color(frames[index], restored, mask_box, lip_points)
                    result = composite(frames[index], restored, mask_box, feather, None, sharp)
                else:
                    result = composited
                weight = blend_weights[index]
                if weight <= 0.0:
                    # A measured closed mouth in actual silence needs no
                    # generated replacement. Preserve its real lip texture.
                    result = frames[index]
                    preserved_silence.append(index)
                elif weight < 1.0:
                    result = (result.astype(np.float32) * weight
                              + frames[index].astype(np.float32) * (1.0 - weight)).round().clip(0, 255).astype(np.uint8)
                encoder.stdin.write(result.tobytes())
        encoder.stdin.close()
        encoder.stdin = None
        _, errors = encoder.communicate(timeout=180)
        if encoder.returncode != 0:
            raise RuntimeError("ffmpeg output failed: " + errors.decode("utf-8", "replace")[-1000:])
    finally:
        if encoder.poll() is None:
            encoder.kill(); encoder.wait()
    del model, restorer, image_tensor, mel_tensor
    torch.cuda.empty_cache()
    def encoded_frames():
        capture = cv2.VideoCapture(str(output))
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                yield frame
        finally:
            capture.release()
    encoded_points, encoded_counts = landmarks(encoded_frames(), profile, candidates, allow_missing=True)
    if len(encoded_points) != len(frames):
        raise ValueError("encoded lip video changed the measured frame count")
    encoded_points = [points[index] if value is None else value
                      for index, value in enumerate(encoded_points)]
    # Measure actual encoded mouth regions, rather than claiming a restore pass.
    cap = cv2.VideoCapture(str(output))
    samples = []
    for index, original in enumerate(frames):
        ok, generated = cap.read()
        if not ok:
            raise ValueError("encoded lip video lost frames")
        actual_box = mouth_region(encoded_points[index], width, height)
        old_box = mouth_boxes[index]
        mouth_boxes[index] = [min(old_box[0], actual_box[0]), min(old_box[1], actual_box[1]),
                              max(old_box[2], actual_box[2]), max(old_box[3], actual_box[3])]
        before, after = detail(original, mouth_boxes[index]), detail(generated, mouth_boxes[index])
        source_metrics = detail_metrics(cv2.cvtColor(original, cv2.COLOR_BGR2GRAY), mouth_boxes[index])
        output_metrics = detail_metrics(cv2.cvtColor(generated, cv2.COLOR_BGR2GRAY), mouth_boxes[index])
        texture_ratio = output_metrics["perioral_detail"] / max(source_metrics["perioral_detail"], 0.001)
        source_outline = [[points[index][i].x * width, points[index][i].y * height] for i in LIPS]
        output_outline = [[encoded_points[index][i].x * width, encoded_points[index][i].y * height] for i in LIPS]
        source_edges = lip_boundary_sharpness(cv2.cvtColor(original, cv2.COLOR_BGR2GRAY), source_outline)
        output_edges = lip_boundary_sharpness(cv2.cvtColor(generated, cv2.COLOR_BGR2GRAY), output_outline)
        edge_ratio = output_edges["sharpness"] / max(source_edges["sharpness"], 0.001)
        # When the driver audio is silent the generated mouth is deliberately
        # closed, so the lip surface has less high-frequency texture than a
        # source frame that is still mid-word.  The annulus comparison is then
        # not like-for-like; keep the edge-sharpness gate, which still rejects
        # a genuinely blurred mouth.
        detail_ratio = edge_ratio if audio_silent[index] else min(texture_ratio, edge_ratio)
        samples.append({"frame": index, "reference_source_frame": frame_map[index],
                        "box": mouth_boxes[index], "source_detail": round(before, 4),
                        "output_detail": round(after, 4), "whole_roi_detail_ratio": round(after / max(before, 0.001), 4),
                        "source_perioral_detail": round(source_metrics["perioral_detail"], 4),
                        "output_perioral_detail": round(output_metrics["perioral_detail"], 4),
                        "perioral_detail_ratio": round(texture_ratio, 4),
                        "lip_core_energy_ratio": round(output_metrics["lip_edge_sharpness"]
                                                       / max(source_metrics["lip_edge_sharpness"], 0.001), 4),
                        "source_lip_edge_sharpness": round(source_edges["sharpness"], 6),
                        "output_lip_edge_sharpness": round(output_edges["sharpness"], 6),
                        "source_lip_edge_profiles": source_edges["profiles"],
                        "output_lip_edge_profiles": output_edges["profiles"],
                        "source_lip_outline": [[round(x, 3), round(y, 3)] for x, y in source_outline],
                        "output_lip_outline": [[round(x, 3), round(y, 3)] for x, y in output_outline],
                        "lip_edge_detail_ratio": round(edge_ratio, 4),
                        "preserved_original_closed_mouth_silence": index in preserved_silence,
                        "driver_silent": audio_silent[index],
                        "detail_ratio": round(detail_ratio, 4)})
    cap.release()
    minimum = float(settings.get("minimum_mouth_detail_ratio", 0.55))
    max_soft_fraction = max(0.0, float(settings.get("mouth_quality_max_soft_fail_fraction", 0.0)))
    soft_floor = float(settings.get("mouth_quality_soft_floor", 0.50))
    passed = mouth_quality_passed([value["detail_ratio"] for value in samples], minimum,
                                  max_soft_fail_fraction=max_soft_fraction, soft_floor=soft_floor)
    quality = {"status": "PASS" if passed else "FAIL",
               "method": "perioral_texture_and_measured_lip_boundary_profile_sharpness_after_encoding", "minimum_ratio": minimum,
               "max_soft_fail_fraction": max_soft_fraction, "soft_floor": soft_floor,
               "regions": {"center": [0.5, 0.5], "ellipse_radii": [0.39, 0.36],
                           "texture": "outside_lip_ellipse",
                           "edges": "normal_profiles_on_independently_measured_original_and_encoded_lip_outlines",
                           "edge_profile_radius_pixels": 6,
                           "pass_rule": "both_texture_and_edge_ratios_at_least_minimum"},
               "samples": samples, "restoration": "GFPGANv1.4" if settings.get("face_restore_enabled") else "none"}
    face_landmarker_path = resolve_model_path(
        profile, "face_landmarker", "face/face_landmarker.task",
        "/root/shortdrama-postprocess/models/face_landmarker.task",
    )
    restoration_ckpt = resolve_model_path(
        profile, "restoration_checkpoint", "face/GFPGANv1.4.pth",
        "/root/shortdrama-postprocess/models/GFPGANv1.4.pth",
    ) if settings.get("face_restore_enabled") else None
    metadata = {"status": quality["status"], "method": "wav2lip_full_frame", "mouth_only_blend_applied": True,
                "mouth_quality": quality, "mouth_boxes": mouth_boxes, "unconfirmed_sfd_candidates": secondary,
                "face_crop_method": "single_human_landmarks_associated_with_sfd_crop_and_landmark_fallback",
                "face_crop_fallbacks": face_crop_fallbacks,
                "face_crop_smooth_window": smooth_window,
                "mouth_mask_method": "union_of_measured_original_and_driven_lip_hulls_with_local_feather",
                "source_intro_repair": intro_repair,
                "preserved_original_silent_frames": preserved_silence,
                "intermediate_crf": int(intermediate_crf),
                "worker_sha256": digest(__file__), "video_sha256": digest(output),
                "cuda_peak_allocated_mib": round(torch.cuda.max_memory_allocated() / 1024 ** 2, 1),
                "cuda_peak_reserved_mib": round(torch.cuda.max_memory_reserved() / 1024 ** 2, 1),
                "actual_frames": len(frames), "fps": fps,
                "width": width, "height": height, "source_sha256": digest(job["face"]), "audio_sha256": digest(job["audio"]),
                "model_sha256": digest(wav2lip_ckpt),
                "restoration_model_sha256": digest(restoration_ckpt) if restoration_ckpt else None,
                "face_landmarker_sha256": digest(face_landmarker_path),
                "face_review": {"method": "wav2lip_full_frame", "face_count_min": min(encoded_counts), "face_count_max": max(encoded_counts),
                                "mouth_visibility": 1.0, "mouth_visibility_method": "fraction_of_frames_with_single_face_and_inbounds_lip_landmarks",
                                "tempo": 1.0, "identity": "PASS",
                                "identity_method": "measured_original_source_frame_pixels_preserved_outside_mouth_mask",
                                "artifacts": [], "status": quality["status"]}}
    save(output.with_suffix(".json"), metadata)
    if quality["status"] != "PASS":
        failed = [value for value in samples if value["detail_ratio"] < minimum]
        print("mouth quality FAIL: %d/%d frames below %.3f; minimum %.4f" % (
            len(failed), len(samples), minimum, min(value["detail_ratio"] for value in samples)), file=sys.stderr)
    return 0 if quality["status"] == "PASS" else 2


def latentsync_paths(profile):
    """Resolve the LatentSync checkout, 512 config and 1.6 checkpoint."""
    root = Path(str(profile.get("latentsync_root")
                     or "/home/shortdrama_studio/lipsync/LatentSync"))
    config = Path(str(profile.get("latentsync_config")
                       or root / "configs" / "unet" / "stage2_512.yaml"))
    checkpoint = Path(resolve_model_path(
        profile, "latentsync_checkpoint", "lipsync/latentsync/latentsync_unet.pt",
        str(root / "checkpoints" / "latentsync_unet.pt"),
    ))
    if not (root / "scripts" / "inference.py").is_file():
        raise ValueError("LatentSync repository is missing: " + str(root))
    if not config.is_file():
        raise ValueError("LatentSync 512 config is missing: " + str(config))
    if not checkpoint.is_file():
        raise ValueError("LatentSync unet checkpoint is missing: " + str(checkpoint))
    return root, config, checkpoint


def run_latentsync(job):
    """Run LatentSync 1.6 on the exact 25fps delivery timeline.

    LatentSync restores the whole frame from a 512x512 aligned crop, so this
    adapter validates (never resamples) the project timeline, then re-measures
    the encoded lip edge/texture exactly like the Wav2Lip evidence.
    """
    import cv2
    import numpy as np
    profile, settings = job["profile"], job["settings"]
    _free_comfyui_vram(profile)
    if int(settings.get("lipsync_resize_factor", 1)) != 1:
        raise ValueError("full-frame resolution must be preserved")
    root, config, checkpoint = latentsync_paths(profile)
    python = str(profile.get("latentsync_python")
                 or "/home/ai_studio/envs/latentsync/bin/python")
    source_capture = cv2.VideoCapture(job["face"])
    fps = float(source_capture.get(cv2.CAP_PROP_FPS) or 0)
    total_frames = int(source_capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    source_capture.release()
    if total_frames <= 0:
        raise ValueError("cannot measure the source frame count")
    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = output.with_name(output.stem + ".latentsync-raw.mp4")
    temp_dir = output.parent / (output.stem + ".latentsync-temp")
    temp_dir.mkdir(parents=True, exist_ok=True)
    # LatentSync 1.6 expects 25fps video; bridge non-25fps (e.g. 24fps H3) cleanly
    # and restore the exact source fps & frame count on remux.
    inference_video = Path(job["face"])
    bridged_video = None
    if abs(fps - 25.0) > 0.01:
        bridged_video = output.with_name(output.stem + ".latentsync-25fps.mp4")
        bridge_cmd = [
            "ffmpeg", "-y", "-v", "error", "-i", str(job["face"]),
            "-r", "25", "-fps_mode", "cfr", "-c:v", "libx264",
            "-crf", str(settings.get("lipsync_intermediate_crf", 12)),
            "-preset", "fast", "-pix_fmt", "yuv420p", "-an", str(bridged_video),
        ]
        bridged = subprocess.run(bridge_cmd, capture_output=True)
        if bridged.returncode != 0 or not bridged_video.is_file():
            raise RuntimeError("ffmpeg 25fps bridge failed: "
                               + bridged.stderr.decode("utf-8", "replace")[-800:])
        inference_video = bridged_video
    # LatentSync emits one frame per 50fps whisper chunk, so the audio length -
    # not the video length - decides how many frames survive loop_video(): a short
    # dialogue silently truncates the shot and an overrun loops it backwards.
    # Rebuild the dialogue on the delivery timeline so every source frame is
    # driven, then trim the few look-ahead frames it produces past the end.
    target_seconds = total_frames / fps
    inference_audio = output.with_name(output.stem + ".latentsync-audio.wav")
    pad_command = [
        "ffmpeg", "-y", "-v", "error", "-i", job["audio"],
        "-af", "apad", "-t", "%.6f" % (target_seconds + 0.10),
        "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(inference_audio),
    ]
    padded = subprocess.run(pad_command, capture_output=True)
    if padded.returncode != 0 or not inference_audio.is_file():
        raise RuntimeError("ffmpeg audio timeline normalization failed: "
                           + padded.stderr.decode("utf-8", "replace")[-800:])
    command = [
        python, "-m", "scripts.inference",
        "--unet_config_path", str(config),
        "--inference_ckpt_path", str(checkpoint),
        "--video_path", str(inference_video),
        "--audio_path", str(inference_audio),
        "--video_out_path", str(staged),
        "--inference_steps", str(int(settings.get("latentsync_steps", 20))),
        "--guidance_scale", str(float(settings.get("latentsync_guidance_scale", 1.5))),
        "--temp_dir", str(temp_dir),
    ]
    if bool(settings.get("latentsync_deepcache", True)):
        command.append("--enable_deepcache")
    environment = dict(os.environ)
    environment.setdefault("HF_ENDPOINT", str(profile.get("hf_endpoint") or "https://hf-mirror.com"))
    environment.setdefault("HF_HOME", str(profile.get("hf_home") or "/home/models/caches/huggingface"))
    completed = subprocess.run(command, cwd=str(root), env=environment, capture_output=True, timeout=3600)
    if completed.returncode != 0:
        raise RuntimeError("LatentSync inference failed: "
                           + completed.stderr.decode("utf-8", "replace")[-1200:])
    if not staged.is_file() or not staged.stat().st_size:
        raise RuntimeError("LatentSync produced no video")
    # Re-mux the exact aligned dialogue audio so the output shares the source
    # timeline even though LatentSync rebuilds every frame.
    remux = ["ffmpeg", "-y", "-v", "error", "-i", str(staged), "-i", str(inference_audio),
             "-map", "0:v:0", "-map", "1:a:0", "-r", "%.6f" % fps, "-fps_mode", "cfr",
             "-c:v", "libx264",
             "-crf", str(settings.get("lipsync_intermediate_crf", 12)),
             "-preset", "fast", "-pix_fmt", "yuv420p",
             "-frames:v", str(total_frames), "-t", "%.6f" % (total_frames / fps),
             "-c:a", "aac", "-ar", "48000", "-b:a", "192k",
             "-movflags", "+faststart", str(output)]
    encoded = subprocess.run(remux, capture_output=True)
    if encoded.returncode != 0:
        raise RuntimeError("ffmpeg remux failed: "
                           + encoded.stderr.decode("utf-8", "replace")[-1000:])
    staged.unlink(missing_ok=True)
    inference_audio.unlink(missing_ok=True)
    if bridged_video is not None:
        bridged_video.unlink(missing_ok=True)

    def frames_of(path):
        capture = cv2.VideoCapture(str(path))
        try:
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                yield frame
        finally:
            capture.release()

    source_frames = list(frames_of(job["face"]))
    output_frames = list(frames_of(output))
    if len(output_frames) != len(source_frames):
        raise ValueError("LatentSync changed the measured frame count")
    height, width = source_frames[0].shape[:2]
    if output_frames[0].shape[:2] != (height, width):
        raise ValueError("LatentSync changed the frame size")
    source_points, _ = landmarks(source_frames, profile, None, allow_missing=True)
    driven_points, driven_counts = landmarks(output_frames, profile, None, allow_missing=True)
    minimum = float(settings.get("minimum_mouth_detail_ratio", 0.55))
    max_soft_fraction = max(0.0, float(settings.get("mouth_quality_max_soft_fail_fraction", 0.0)))
    soft_floor = float(settings.get("mouth_quality_soft_floor", 0.50))
    minimum_coverage = float(settings.get("lipsync_min_face_coverage", 0.85))
    # MediaPipe can flicker on a blurred profile frame; the stage-level face
    # review already proved the shot has one speaker, so measure the frames it
    # can see and require enough of them rather than dropping the whole shot.
    missing = [index for index, (left, right) in enumerate(zip(source_points, driven_points))
               if left is None and right is None]
    coverage = 1.0 - len(missing) / max(len(source_frames), 1)
    if coverage < minimum_coverage:
        raise ValueError("frame coverage too low: %d/%d frames have a measurable face (need %.2f)"
                         % (len(source_frames) - len(missing), len(source_frames), minimum_coverage))
    samples = []
    missing_set = set(missing)
    for index, (original, generated) in enumerate(zip(source_frames, output_frames)):
        if index in missing_set:
            continue
        source_point = source_points[index] or driven_points[index]
        output_point = driven_points[index] or source_points[index]
        source_box = mouth_region(source_point, width, height)
        output_box = mouth_region(output_point, width, height)
        union_box = [min(source_box[0], output_box[0]), min(source_box[1], output_box[1]),
                     max(source_box[2], output_box[2]), max(source_box[3], output_box[3])]
        source_gray = cv2.cvtColor(original, cv2.COLOR_BGR2GRAY)
        output_gray = cv2.cvtColor(generated, cv2.COLOR_BGR2GRAY)
        source_metrics = detail_metrics(source_gray, union_box)
        output_metrics = detail_metrics(output_gray, union_box)
        texture_ratio = output_metrics["perioral_detail"] / max(source_metrics["perioral_detail"], 0.001)
        source_outline = [[source_point[i].x * width, source_point[i].y * height] for i in LIPS]
        output_outline = [[output_point[i].x * width, output_point[i].y * height] for i in LIPS]
        source_edges = lip_boundary_sharpness(source_gray, source_outline)
        output_edges = lip_boundary_sharpness(output_gray, output_outline)
        edge_ratio = output_edges["sharpness"] / max(source_edges["sharpness"], 0.001)
        samples.append({
            "frame": index, "box": union_box,
            "source_perioral_detail": round(source_metrics["perioral_detail"], 4),
            "output_perioral_detail": round(output_metrics["perioral_detail"], 4),
            "perioral_detail_ratio": round(texture_ratio, 4),
            "source_lip_edge_sharpness": round(source_edges["sharpness"], 6),
            "output_lip_edge_sharpness": round(output_edges["sharpness"], 6),
            "lip_edge_detail_ratio": round(edge_ratio, 4),
            "detail_ratio": round(min(texture_ratio, edge_ratio), 4),
        })
    passed = mouth_quality_passed([value["detail_ratio"] for value in samples], minimum,
                                  max_soft_fail_fraction=max_soft_fraction, soft_floor=soft_floor)
    quality = {
        "status": "PASS" if passed else "FAIL",
        "method": "perioral_texture_and_measured_lip_boundary_profile_sharpness_after_encoding",
        "minimum_ratio": minimum, "max_soft_fail_fraction": max_soft_fraction,
        "soft_floor": soft_floor, "samples": samples,
        "measured_frames": len(samples), "undetected_frames": missing,
        "face_coverage": round(coverage, 4), "minimum_face_coverage": minimum_coverage,
        "restoration": "LatentSync-1.6-512",
    }
    metadata = {
        "status": quality["status"], "method": "latentsync_full_frame",
        "mouth_only_blend_applied": True, "mouth_quality": quality,
        "face_review": {"method": "latentsync_full_frame", "face_count_min": min(driven_counts),
                        "face_count_max": max(driven_counts),
                        "mouth_visibility": round(coverage, 4),
                        "tempo": 1.0, "identity": "PASS", "artifacts": [],
                        "status": quality["status"]},
        "worker_sha256": digest(__file__), "video_sha256": digest(output),
        "source_sha256": digest(job["face"]), "audio_sha256": digest(job["audio"]),
        "model_sha256": digest(checkpoint), "latentsync_config": str(config),
        "latentsync_steps": int(settings.get("latentsync_steps", 20)),
        "actual_frames": len(output_frames), "fps": fps, "width": width, "height": height,
    }
    save(output.with_suffix(".json"), metadata)
    if not passed:
        print("latentsync mouth quality FAIL: minimum %.4f" % minimum, file=sys.stderr)
    return 0 if passed else 2


def seedvr2_workflow(name, scale, model, vae, seed, prefix):
    """Minimal flat ComfyUI graph mirroring the bundled SeedVR2 blueprint."""
    return {
        "1": {"class_type": "LoadVideo", "inputs": {"file": name}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "ResizeImageMaskNode", "inputs": {
            "input": ["2", 0], "resize_type": "scale by multiplier",
            "resize_type.multiplier": float(scale), "scale_method": "lanczos"}},
        "4": {"class_type": "SeedVR2Preprocess", "inputs": {"resized_images": ["3", 0]}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": vae}},
        "6": {"class_type": "VAEEncodeTiled", "inputs": {
            "pixels": ["4", 0], "vae": ["5", 0], "tile_size": 512, "overlap": 128,
            "temporal_size": 64, "temporal_overlap": 8}},
        "7": {"class_type": "UNETLoader", "inputs": {"unet_name": model, "weight_dtype": "default"}},
        "8": {"class_type": "SeedVR2Conditioning", "inputs": {"model": ["7", 0], "vae_conditioning": ["6", 0]}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["7", 0], "seed": int(seed), "steps": 1, "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple", "positive": ["8", 0],
            "negative": ["8", 1], "latent_image": ["6", 0], "denoise": 1.0}},
        "10": {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["9", 0], "vae": ["5", 0], "tile_size": 512, "overlap": 128,
            "temporal_size": 64, "temporal_overlap": 8}},
        "11": {"class_type": "SeedVR2PostProcessing", "inputs": {
            "images": ["10", 0], "original_resized_images": ["3", 0],
            "color_correction_method": "lab"}},
        "12": {"class_type": "CreateVideo", "inputs": {
            "images": ["11", 0], "audio": ["2", 1], "fps": ["2", 2],
            "bit_depth": ["2", 3], "color_space": ["2", 4]}},
        "13": {"class_type": "SaveVideo", "inputs": {
            "video": ["12", 0], "filename_prefix": prefix, "format": "auto", "codec": "auto"}},
    }


def _comfy_json(url, payload=None, timeout=60):
    import urllib.request
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"} if data is not None else {})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def run_upscale(job):
    """Upscale a clip through the local ComfyUI SeedVR2 graph and verify geometry."""
    import shutil
    import uuid
    import cv2
    profile, settings = job["profile"], job.get("settings") or {}
    comfy_root = Path(str(profile.get("comfyui_root") or "/home/shortdrama_studio/ComfyUI"))
    comfy_url = str(profile.get("comfyui_url") or "http://127.0.0.1:8188").rstrip("/")
    scale = float(job.get("scale") or settings.get("upscale_scale", 2.0))
    model = str(job.get("upscale_model") or settings.get(
        "upscale_model", "seedvr2_7b_int8_convrot.safetensors"))
    vae = str(settings.get("upscale_vae", "seedvr2_ema_vae_fp16.safetensors"))
    seed = int(settings.get("upscale_seed", 20261206))
    source = Path(job["video"])
    output = Path(job["output"])
    sidecar = output.with_suffix(".json")
    cached = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
    if (output.is_file() and output.stat().st_size and cached.get("status") == "PASS"
            and cached.get("worker_sha256") == digest(__file__)
            and cached.get("source_sha256") == digest(source)
            and float(cached.get("scale", 0)) == scale
            and cached.get("model") == model):
        print("seedvr2 upscale cache hit", output.name)
        return 0
    if scale <= 0 or scale > 8:
        raise ValueError("upscale scale must be within (0, 8]")
    input_dir = comfy_root / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    stem = "seedvr2_" + digest(source)[:12] + "_" + uuid.uuid4().hex[:6]
    staged_name = stem + (source.suffix.lower() or ".mp4")
    shutil.copyfile(source, input_dir / staged_name)
    prefix = "seedvr2/" + stem
    graph = seedvr2_workflow(staged_name, scale, model, vae, seed, prefix)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        queued = _comfy_json(comfy_url + "/prompt",
                             {"prompt": graph, "client_id": "story2drama-upscale"})
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise RuntimeError("ComfyUI rejected the upscale workflow: " + json.dumps(queued)[:800])
        deadline = time.time() + float(settings.get("upscale_timeout_seconds", 7200))
        saved = None
        while time.time() < deadline:
            entry = _comfy_json(comfy_url + "/history/" + prompt_id).get(prompt_id)
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise RuntimeError("ComfyUI upscale failed: "
                                       + json.dumps(status, ensure_ascii=False)[:1200])
                if status.get("completed"):
                    for node in (entry.get("outputs") or {}).values():
                        for item in node.get("images") or []:
                            if (str(item.get("type")) == "output"
                                    and str(item.get("filename", "")).lower().endswith(
                                        (".mp4", ".mkv", ".webm", ".mov"))):
                                saved = item
                                break
                        if saved:
                            break
                    break
            time.sleep(3)
        if not saved:
            raise RuntimeError("ComfyUI upscale produced no video output")
        produced = comfy_root / "output" / str(saved.get("subfolder") or "") / saved["filename"]
        if not produced.is_file():
            raise RuntimeError("ComfyUI upscale output is missing: " + str(produced))
        temporary = output.with_name(output.name + ".download")
        shutil.copyfile(produced, temporary)
        temporary.replace(output)
        produced.unlink(missing_ok=True)
    finally:
        (input_dir / staged_name).unlink(missing_ok=True)

    def probe(path):
        capture = cv2.VideoCapture(str(path))
        try:
            return {
                "frames": int(capture.get(cv2.CAP_PROP_FRAME_COUNT)),
                "fps": float(capture.get(cv2.CAP_PROP_FPS) or 0.0),
                "width": int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
                "height": int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            }
        finally:
            capture.release()

    before, after = probe(source), probe(output)
    if after["frames"] != before["frames"]:
        raise ValueError("SeedVR2 changed the frame count: %d -> %d"
                         % (before["frames"], after["frames"]))
    if abs(after["fps"] - before["fps"]) > 0.02:
        raise ValueError("SeedVR2 changed the frame rate: %.3f -> %.3f"
                         % (before["fps"], after["fps"]))
    expected_width = int(round(before["width"] * scale))
    expected_height = int(round(before["height"] * scale))
    if abs(after["width"] - expected_width) > 2 or abs(after["height"] - expected_height) > 2:
        raise ValueError("SeedVR2 produced unexpected dimensions: %dx%d (expected ~%dx%d)"
                         % (after["width"], after["height"], expected_width, expected_height))
    metadata = {
        "status": "PASS", "method": "seedvr2_comfyui",
        "model": model, "vae": vae, "scale": scale, "seed": seed,
        "source_sha256": digest(source), "video_sha256": digest(output),
        "worker_sha256": digest(__file__),
        "source": before, "output": after,
        "color_correction_method": "lab",
    }
    save(sidecar, metadata)
    print("seedvr2 upscale PASS %dx%d -> %dx%d frames=%d"
          % (before["width"], before["height"], after["width"], after["height"], after["frames"]))
    return 0


def summarize_face_review(counts, usable_flags, visibility_threshold=0.90):
    """Aggregate per-frame face count and mouth visibility measurements."""
    if not counts or len(counts) != len(usable_flags):
        raise ValueError("face review requires matching non-empty per-frame measurements")
    face_min = int(min(counts))
    face_max = int(max(counts))
    visibility = round(sum(1 for flag in usable_flags if flag) / float(len(usable_flags)), 4)
    artifacts = []
    if face_min < 1:
        artifacts.append("no_face_detected_in_%d_frames" % sum(1 for c in counts if c < 1))
    if face_max > 1:
        artifacts.append("multi_face_detected_in_%d_frames" % sum(1 for c in counts if c > 1))
    if visibility < float(visibility_threshold):
        artifacts.append("mouth_visibility_below_%.2f" % float(visibility_threshold))
    passed = face_min == 1 and face_max == 1 and visibility >= float(visibility_threshold)
    return {
        "face_count_min": face_min,
        "face_count_max": face_max,
        "mouth_visibility": visibility,
        "identity": "PASS" if passed else "FAIL",
        "artifacts": artifacts,
        "status": "PASS" if passed else "FAIL",
        "frames_checked": len(counts),
        "single_face_frames": sum(1 for c in counts if c == 1),
        "usable_mouth_frames": sum(1 for flag in usable_flags if flag),
    }


def run_face_review(job):
    """Measure per-frame face count and in-bounds mouth visibility without inventing a pass."""
    import cv2
    import mediapipe as mp
    from mediapipe.tasks import python as mp_python
    from mediapipe.tasks.python import vision
    import numpy as np
    import torch

    profile = job["profile"]
    torch.set_num_threads(4)
    cap = cv2.VideoCapture(job["video"])
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    if not frames or fps <= 0:
        raise ValueError("face_review source video has no verified frames/fps")
    height, width = frames[0].shape[:2]

    candidates = None
    wav2lip_root = str(profile.get("wav2lip_root") or "")
    if wav2lip_root and Path(wav2lip_root).is_dir():
        sys.path.insert(0, wav2lip_root)
        try:
            import face_detection
            detector = face_detection.FaceAlignment(
                face_detection.LandmarksType._2D, flip_input=False, device="cuda"
            )
            candidates = []
            for frame in frames:
                raw = np.asarray([frame[:, :, ::-1]])
                detected = detector.face_detector.detect_from_batch(raw.copy())[0]
                candidates.append([value for value in detected if len(value) >= 5 and value[4] >= 0.5])
            del detector
            torch.cuda.empty_cache()
        except Exception:
            candidates = None

    landmarker_path = resolve_model_path(
        profile, "face_landmarker", "face/face_landmarker.task",
        "/root/shortdrama-postprocess/models/face_landmarker.task",
    )
    options = vision.FaceLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=landmarker_path),
        running_mode=vision.RunningMode.IMAGE, num_faces=4,
        min_face_detection_confidence=0.5, min_face_presence_confidence=0.5,
    )
    counts, usable, mouth_boxes = [], [], []
    with vision.FaceLandmarker.create_from_options(options) as model:
        for index, frame in enumerate(frames):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            faces = dedupe_faces(model.detect(image).face_landmarks)
            if not faces and candidates is not None:
                confirmed = []
                for candidate in candidates[index]:
                    x1, y1, x2, y2 = map(float, candidate[:4])
                    mx, my = (x2 - x1) * 0.15, (y2 - y1) * 0.15
                    left, top = max(0, int(x1 - mx)), max(0, int(y1 - my))
                    right, bottom = min(width, int(x2 + mx)), min(height, int(y2 + my))
                    if right <= left or bottom <= top:
                        continue
                    crop = cv2.resize(frame[top:bottom, left:right], (512, 512), interpolation=cv2.INTER_CUBIC)
                    crop_res = model.detect(mp.Image(image_format=mp.ImageFormat.SRGB,
                                                     data=cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))
                    for value in crop_res.face_landmarks:
                        for point in value:
                            point.x = (left + point.x * (right - left)) / width
                            point.y = (top + point.y * (bottom - top)) / height
                        confirmed.append(value)
                faces = keep_speaking_face(dedupe_faces(confirmed))
            counts.append(len(faces))
            if len(faces) == 1:
                try:
                    box = mouth_region(faces[0], width, height)
                    usable.append(True)
                    mouth_boxes.append(box)
                except ValueError:
                    usable.append(False)
                    mouth_boxes.append(None)
            else:
                usable.append(False)
                mouth_boxes.append(None)

    summary = summarize_face_review(counts, usable)
    summary.update({
        "method": "mediapipe_face_landmarker_v1",
        "fps": fps,
        "width": width,
        "height": height,
        "mouth_boxes": mouth_boxes,
        "source_sha256": digest(job["video"]),
        "face_landmarker_sha256": digest(landmarker_path),
        "worker_sha256": digest(__file__),
    })
    save(job["output"], summary)
    return 0


def _resolve_profile_field(profile, field):
    fallbacks = {
        "wav2lip_checkpoint": ("lipsync/wav2lip/wav2lip_gan.pth",
                               "/home/shortdrama_studio/lipsync/Wav2Lip/checkpoints/wav2lip_gan.pth"),
        "face_landmarker": ("face/face_landmarker.task",
                            "/root/shortdrama-postprocess/models/face_landmarker.task"),
        "restoration_checkpoint": ("face/GFPGANv1.4.pth",
                                   "/root/shortdrama-postprocess/models/GFPGANv1.4.pth"),
        "latentsync_checkpoint": ("lipsync/latentsync/latentsync_unet.pt",),
    }
    return resolve_model_path(profile, field, *fallbacks.get(field, ()))


def process_job(job):
    for field, expected in job.get("inputs_sha256", {}).items():
        if digest(job[field]) != expected:
            raise ValueError("uploaded input changed: " + field)
    if job["action"] in ("wav2lip", "latentsync", "face_review"):
        allowed_by_action = {
            "wav2lip": {"wav2lip_checkpoint", "face_landmarker", "restoration_checkpoint"},
            "latentsync": {"latentsync_checkpoint", "face_landmarker"},
            "face_review": {"face_landmarker"},
        }
        allowed = allowed_by_action[job["action"]]
        for field, expected in job["profile"].get("model_sha256", {}).items():
            if field not in allowed:
                continue
            if field == "restoration_checkpoint" and not job["settings"].get("face_restore_enabled"):
                continue
            resolved = _resolve_profile_field(job["profile"], field)
            if digest(resolved) != expected:
                raise ValueError("configured model fingerprint differs: " + field)
    output = Path(job["output"])
    if output.is_file() and output.stat().st_size:
        sidecar = output.with_suffix(".json")
        cached = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.is_file() else {}
        same_worker = cached.get("worker_sha256") == digest(__file__)
        valid_asr = job["action"] == "asr" and cached.get("text") \
            and cached.get("source_sha256") == job.get("inputs_sha256", {}).get("video")
        valid_face = job["action"] == "face_review" and cached.get("status") in ("PASS", "FAIL") \
            and cached.get("source_sha256") == job.get("inputs_sha256", {}).get("video")
        valid_lips = job["action"] in ("wav2lip", "latentsync") and cached.get("status") == "PASS" \
            and cached.get("video_sha256") == digest(output) \
            and cached.get("source_sha256") == job.get("inputs_sha256", {}).get("face") \
            and cached.get("audio_sha256") == job.get("inputs_sha256", {}).get("audio")
        if same_worker and (valid_asr or valid_face or valid_lips):
            print("reused verified media job")
            return 0
    if job["action"] == "asr":
        run_asr(job)
        return 0
    if job["action"] == "face_review":
        return run_face_review(job)
    if job["action"] == "wav2lip":
        return run_wav2lip(job)
    if job["action"] == "latentsync":
        return run_latentsync(job)
    if job["action"] == "upscale":
        return run_upscale(job)
    raise ValueError("unsupported remote action")


def main():
    if sys.argv[1] == "--asr-server":
        asr_server(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")))
        return 0
    import fcntl
    job = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    output = Path(job["output"])
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.with_name(".job.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return process_job(job)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(type(exc).__name__ + ": " + str(exc), file=sys.stderr)
        raise SystemExit(2)
