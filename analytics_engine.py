import argparse
import base64
import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime

import cv2
import numpy as np

# REMOVED: from ultralytics import YOLO from global scope to prevent server boot OOM crashes
from drill_analytics import run_drill_analysis

# --- 1. DRILL ZONE DEFINITIONS (Polygon Screen Coordinates) ---
DRILL_ZONES = {
    "zone_1_slalom": np.array([[50, 400], [300, 400], [350, 700], [10, 700]], np.int32),   # Left Foreground
    "zone_2_passing": np.array([[400, 300], [800, 300], [850, 550], [350, 550]], np.int32),  # Center/Right Midground
    "zone_3_shooting": np.array([[500, 150], [900, 150], [900, 280], [450, 280]], np.int32),  # Far Background Goal
}

# --- 2. HOMOGRAPHY MATRIX SETUP (Pixel-to-Meter Calibration) ---
SRC_PIXEL_PTS = np.float32([[10, 700], [850, 550], [900, 150], [50, 400]])
DST_METER_PTS = np.float32([[0, 0], [15, 0], [15, 20], [0, 20]])
HOMOGRAPHY_MATRIX, _ = cv2.findHomography(SRC_PIXEL_PTS, DST_METER_PTS)

# [MEMORY FIX] Analyze roughly this many frames per second of video instead of every frame.
# Raise it (e.g. 15) if player IDs start switching; lower it (e.g. 6) for even less memory/CPU.
ANALYSIS_FPS = 10

DRILL_PARAMETER_SPECS = {
    "sprint_accel": {
        "label": "Sprint / Movement Speed",
        "unit": "km/h",
        "target": ">= 15.0 km/h",
        "min_val": 15.0,
        "description": "Measures movement speed across tracked pitch segments during the drill.",
    },
    "pass_accuracy": {
        "label": "Passing / Execution Accuracy",
        "unit": "%",
        "target": ">= 75%",
        "min_val": 75.0,
        "description": "Evaluates execution accuracy and control consistency during the drill.",
    },
    "lateral_displacement": {
        "label": "Lateral Displacement / Cut Spread",
        "unit": "m",
        "target": ">= 1.5 m",
        "min_val": 1.5,
        "description": "Measures lateral pitch movement and directional change spread across calibrated coordinates.",
    },
}


def _cleanup_file(path: str | None) -> None:
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def build_player_parameters(sprint_speed, pass_acc, lateral_disp_m):
    raw_items = [("sprint_accel", float(sprint_speed or 0.0))]
    if pass_acc is not None:  # passing accuracy is only reported for passing drills
        raw_items.append(("pass_accuracy", float(pass_acc)))
    raw_items.append(("lateral_displacement", round(float(lateral_disp_m or 0.0), 2)))
    parameters = []
    for key, val in raw_items:
        spec = DRILL_PARAMETER_SPECS[key]
        passed = val >= spec["min_val"]
        parameters.append({
            "key": key,
            "label": spec["label"],
            "value": val,
            "unit": spec["unit"],
            "target": spec["target"],
            "passed": passed,
            "status": "PASS" if passed else "FAIL",
            "description": spec["description"],
            "reason": (
                f"Met target ({val} {spec['unit']} vs {spec['target']})."
                if passed
                else f"Below target ({val} {spec['unit']}, required {spec['target']})."
            ),
        })
    return parameters


def get_real_world_coords(pixel_x, pixel_y):
    """Transforms video pixel coordinates into actual pitch metrics (meters)"""
    point = np.array([[[float(pixel_x), float(pixel_y)]]], dtype=np.float32)
    real_pt = cv2.perspectiveTransform(point, HOMOGRAPHY_MATRIX)
    return real_pt[0][0]  # Returns [meters_x, meters_y]


def assign_drill_zone(feet_x, feet_y):
    """Determines which active polygon drill zone the player's feet belong to"""
    feet_point = (float(feet_x), float(feet_y))
    for zone_name, polygon in DRILL_ZONES.items():
        if cv2.pointPolygonTest(polygon, feet_point, False) >= 0:
            return zone_name
    return "general_field"


def crop_player_avatar(frame, bbox):
    """Crops the player bounding box from frame and converts to Base64 image"""
    x1, y1, x2, y2 = [int(v) for v in bbox]
    x1 = max(0, x1)
    y1 = max(0, y1)
    x2 = min(frame.shape[1], x2)
    y2 = min(frame.shape[0], y2)
    if x2 <= x1 or y2 <= y1:
        return None
    crop = frame[y1:y2, x1:x2]
    if crop.size == 0:
        return None
    _, buffer = cv2.imencode(".jpg", crop)
    return f"data:image/jpeg;base64,{base64.b64encode(buffer).decode('utf-8')}"


# --- 3. RE-ID FEATURE EMBEDDING ENGINE ---
def extract_visual_embedding(image):
    """Extracts a normalized visual feature vector combining HSV color histogram & HOG texture."""
    if image is None or image.size == 0:
        return None

    resized = cv2.resize(image, (64, 128))
    hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV)

    # Color feature vector (HSV histogram)
    hist_h = cv2.calcHist([hsv], [0], None, [16], [0, 180])
    hist_s = cv2.calcHist([hsv], [1], None, [8], [0, 256])
    hist_v = cv2.calcHist([hsv], [2], None, [8], [0, 256])
    color_vec = np.concatenate([hist_h, hist_s, hist_v]).flatten()
    color_vec /= (np.linalg.norm(color_vec) + 1e-6)

    # Texture feature vector (Gradients)
    gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    mag, angle = cv2.cartToPolar(gx, gy, angleInDegrees=True)
    grad_hist, _ = np.histogram(angle, bins=16, range=(0, 360), weights=mag)
    grad_vec = grad_hist.astype(np.float32)
    grad_vec /= (np.linalg.norm(grad_vec) + 1e-6)

    embedding = np.concatenate([color_vec, grad_vec])
    return embedding / (np.linalg.norm(embedding) + 1e-6)


def compute_similarity(emb1, emb2):
    """Cosine similarity between two embeddings (1.0 = exact match)."""
    if emb1 is None or emb2 is None:
        return 0.0
    return float(np.dot(emb1, emb2))


def build_registered_embeddings(registered_players_db):
    """Pre-computes visual embeddings for all registered players in DB."""
    embeddings = {}
    if not isinstance(registered_players_db, dict):
        return embeddings
    for p_id, p_info in registered_players_db.items():
        if not isinstance(p_info, dict):
            continue
        img_path = p_info.get("image_path")
        if img_path and os.path.exists(img_path):
            img = cv2.imread(img_path)
            emb = extract_visual_embedding(img)
            if emb is not None:
                embeddings[p_id] = {
                    "player_id": p_id,
                    "name": p_info.get("player_name") or p_info.get("full_name") or p_id,
                    "group_id": p_info.get("group_id", "default_group"),
                    "embedding": emb,
                    "official_photo": img_path,
                }
    return embeddings


def resolve_reid_identity(crop_img, registered_embeddings, threshold=0.55):
    """Matches a bounding box crop against registered embeddings."""
    crop_emb = extract_visual_embedding(crop_img)
    if crop_emb is None or not registered_embeddings:
        return None, 0.0

    best_match = None
    best_score = -1.0

    for _, reg_data in registered_embeddings.items():
        sim = compute_similarity(crop_emb, reg_data["embedding"])
        if sim > best_score:
            best_score = sim
            best_match = reg_data

    if best_score >= threshold:
        return best_match, best_score
    return None, best_score


def resolve_reid_identity_dynamic(crop_img, group_embeddings_db, threshold=0.45):
    """
    Dynamically compares candidate crop against ANY size group roster (2, 3, 5+ players).
    Returns match only if similarity clears threshold.
    """
    crop_emb = extract_visual_embedding(crop_img)
    if crop_emb is None or not group_embeddings_db:
        return None, 0.0

    best_match = None
    best_score = -1.0

    for _, reg_data in group_embeddings_db.items():
        sim = compute_similarity(crop_emb, reg_data["embedding"])
        if sim > best_score:
            best_score = sim
            best_match = reg_data

    if best_score >= threshold:
        return best_match, best_score

    return None, best_score


def _find_matching_canonical_id(crop_emb, meter_x, meter_y, current_sec, canonical_players, max_gap_sec=6.0):
    """Matches a reappearing detection against recently unseen canonical players."""
    if crop_emb is None:
        return None, 0.0

    best_cid = None
    best_score = -1.0

    for cid, st in canonical_players.items():
        gap_sec = current_sec - st["last_seen_sec"]
        if gap_sec < 0 or gap_sec > max_gap_sec:
            continue

        vis_sim = compute_similarity(crop_emb, st.get("embedding"))
        dist_m = float(np.hypot(meter_x - st["last_pos"][0], meter_y - st["last_pos"][1]))
        max_plausible_m = max(3.0, gap_sec * 8.0)
        prox_score = max(0.0, 1.0 - (dist_m / max_plausible_m))

        combined = (0.65 * vis_sim) + (0.35 * prox_score)
        if vis_sim >= 0.45 and combined > best_score:
            best_score = combined
            best_cid = cid

    return best_cid, best_score


def _encode_browser_mp4(raw_path: str, final_path: str) -> str | None:
    if not raw_path or not os.path.exists(raw_path) or os.path.getsize(raw_path) == 0:
        _cleanup_file(raw_path)
        return None
    if shutil.which("ffmpeg"):
        try:
            proc = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    raw_path,
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-movflags",
                    "+faststart",
                    final_path,
                ],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if proc.returncode == 0 and os.path.exists(final_path) and os.path.getsize(final_path) > 0:
                _cleanup_file(raw_path)
                return final_path
        except Exception as exc:
            print(f"[ANNOTATED VIDEO FFMPEG WARNING]: {exc}", flush=True)
    return raw_path


# --- 4. MAIN COMPUTER VISION PIPELINE ---
def process_drill_and_match_leaderboard(
    video_path,
    registered_players_db,
    player_visual_ids=None,
    group_id=None,
    drill_title="Simultaneous Multi-Group Telemetry",
    target_player_id=None,
):
    # ✅ Lazy load YOLO locally to avoid loading PyTorch during server startup
    from ultralytics import YOLO

    yolo_model = YOLO("yolov8n.pt")

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        return None

    registered_embeddings = build_registered_embeddings(registered_players_db)
    tracked_performance = {}
    track_to_canonical = {}
    canonical_counter = 0

    source_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if source_fps != source_fps or source_fps <= 0:  # NaN / invalid guard
        source_fps = 30.0
    frame_stride = max(1, int(round(source_fps / ANALYSIS_FPS)))

    frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 640)
    frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 480)
    out_fps = max(1.0, min(source_fps, float(ANALYSIS_FPS)))

    annotated_dir = os.path.join(tempfile.gettempdir(), "campus_league_annotated")
    os.makedirs(annotated_dir, exist_ok=True)
    token = f"{os.getpid()}_{os.path.splitext(os.path.basename(video_path))[0]}"
    raw_out_path = os.path.join(annotated_dir, f"raw_{token}.mp4")
    final_out_path = os.path.join(annotated_dir, f"annotated_{token}.mp4")

    writer = cv2.VideoWriter(raw_out_path, cv2.VideoWriter_fourcc(*"mp4v"), out_fps, (frame_w, frame_h))
    track_trails = {}
    seen_zones = set()
    events = []

    frame_index = 0
    while cap.isOpened():
        # [MEMORY FIX] grab() advances one frame cheaply; only retrieve() the ones we analyze.
        if not cap.grab():
            break

        frame_index += 1  # still counts SOURCE frames, so timing math stays correct
        if frame_index % frame_stride != 0:
            continue

        ret, frame = cap.retrieve()
        if not ret or frame is None:
            continue

        results = yolo_model.track(
            frame,
            persist=True,
            classes=[0],
            tracker="custom_bytetrack.yaml",
            conf=0.35,
            verbose=False,  # [MEMORY FIX] stop per-frame console logging
        )

        if results and results[0].boxes is not None and results[0].boxes.id is not None:
            boxes = results[0].boxes.xyxy.cpu().numpy()
            track_ids = results[0].boxes.id.int().cpu().numpy()
            current_sec = round(frame_index / source_fps, 1)

            for box, track_id in zip(boxes, track_ids):
                x1, y1, x2, y2 = map(int, box)
                feet_x, feet_y = (x1 + x2) / 2.0, float(y2)
                active_zone = assign_drill_zone(feet_x, feet_y)
                meter_x, meter_y = get_real_world_coords(feet_x, feet_y)
                meter_x, meter_y = float(meter_x), float(meter_y)

                crop = frame[max(0, y1):min(frame.shape[0], y2), max(0, x1):min(frame.shape[1], x2)]
                crop_emb = extract_visual_embedding(crop)

                if track_id not in track_to_canonical:
                    matched_info, reid_score = resolve_reid_identity(crop, registered_embeddings)

                    # Prioritise the selected player when an ID is supplied:
                    # a detection matched to a different registered player is treated as unregistered.
                    if target_player_id is not None:
                        if matched_info and str(matched_info["player_id"]) != str(target_player_id):
                            matched_info = None

                    if matched_info:
                        canonical_id = matched_info["player_id"]
                        p_name = matched_info["name"]
                        p_group = matched_info["group_id"]
                        is_registered = True
                    else:
                        reappeared_cid, reappeared_score = _find_matching_canonical_id(
                            crop_emb, meter_x, meter_y, current_sec, tracked_performance
                        )
                        if reappeared_cid is not None:
                            canonical_id = reappeared_cid
                            existing_st = tracked_performance[canonical_id]
                            p_name = existing_st["name"]
                            p_group = existing_st["group_id"]
                            is_registered = existing_st["is_registered"]
                            reid_score = max(existing_st["reid_confidence"], reappeared_score)
                        else:
                            canonical_counter += 1
                            base_cid = f"Tracked_{track_id}"
                            canonical_id = base_cid if base_cid not in tracked_performance else f"{base_cid}_{canonical_counter}"
                            p_name = f"Athlete #{track_id}"
                            p_group = group_id or "default_group"
                            is_registered = False

                    track_to_canonical[track_id] = canonical_id

                    if canonical_id not in tracked_performance:
                        base64_crop = crop_player_avatar(frame, (x1, y1, x2, y2))
                        tracked_performance[canonical_id] = {
                            "track_id": track_id,
                            "player_id": canonical_id,
                            "name": p_name,
                            "group_id": p_group,
                            "avatar_crop": base64_crop,
                            "video_crop": base64_crop,
                            "is_registered": is_registered,
                            "reid_confidence": round(reid_score, 2),
                            "assigned_zone": active_zone,
                            "embedding": crop_emb,
                            # [MEMORY FIX] running totals instead of an ever-growing positions list
                            "last_pos": (meter_x, meter_y),
                            "total_dist": 0.0,
                            "n_pos": 1,
                            "sum_x": meter_x,
                            "sum_x2": meter_x * meter_x,
                            "start_frame": frame_index,
                            "last_frame": frame_index,
                            "last_seen_sec": current_sec,
                            "bbox": (x1, y1, x2, y2),
                        }
                    else:
                        pdata_live = tracked_performance[canonical_id]
                        gap_sec = max(0.0, current_sec - pdata_live["last_seen_sec"])
                        if gap_sec <= 2.5:
                            last_x, last_y = pdata_live["last_pos"]
                            pdata_live["total_dist"] += float(np.hypot(last_x - meter_x, last_y - meter_y))
                        if crop_emb is not None and pdata_live.get("embedding") is not None:
                            blended = (0.7 * pdata_live["embedding"]) + (0.3 * crop_emb)
                            pdata_live["embedding"] = blended / (np.linalg.norm(blended) + 1e-6)
                        elif crop_emb is not None:
                            pdata_live["embedding"] = crop_emb
                        pdata_live["track_id"] = track_id
                        pdata_live["last_pos"] = (meter_x, meter_y)
                        pdata_live["n_pos"] += 1
                        pdata_live["sum_x"] += meter_x
                        pdata_live["sum_x2"] += meter_x * meter_x
                        pdata_live["last_frame"] = frame_index
                        pdata_live["last_seen_sec"] = current_sec
                        pdata_live["bbox"] = (x1, y1, x2, y2)
                else:
                    canonical_id = track_to_canonical[track_id]
                    pdata_live = tracked_performance[canonical_id]
                    last_x, last_y = pdata_live["last_pos"]
                    pdata_live["total_dist"] += float(np.hypot(last_x - meter_x, last_y - meter_y))
                    if crop_emb is not None and pdata_live.get("embedding") is not None:
                        blended = (0.85 * pdata_live["embedding"]) + (0.15 * crop_emb)
                        pdata_live["embedding"] = blended / (np.linalg.norm(blended) + 1e-6)
                    pdata_live["last_pos"] = (meter_x, meter_y)
                    pdata_live["n_pos"] += 1
                    pdata_live["sum_x"] += meter_x
                    pdata_live["sum_x2"] += meter_x * meter_x
                    pdata_live["last_frame"] = frame_index
                    pdata_live["last_seen_sec"] = current_sec
                    pdata_live["bbox"] = (x1, y1, x2, y2)

                pdata = tracked_performance[canonical_id]
                if not events:
                    events.append({
                        "label": "Tracking Started",
                        "sec": current_sec,
                        "detail": f"First tracked athlete ({pdata['name']})",
                    })

                zone_key = f"{canonical_id}:{active_zone}"
                if active_zone != "general_field" and zone_key not in seen_zones:
                    seen_zones.add(zone_key)
                    events.append({
                        "label": f"Entered {active_zone.replace('_', ' ').title()}",
                        "sec": current_sec,
                        "detail": pdata["name"],
                    })

                trail = track_trails.setdefault(canonical_id, [])
                trail.append((int(feet_x), int(feet_y)))
                if len(trail) > 40:
                    trail.pop(0)

                if len(trail) >= 2:
                    pts = np.array(trail, dtype=np.int32).reshape((-1, 1, 2))
                    cv2.polylines(frame, [pts], isClosed=False, color=(0, 255, 255), thickness=2)

                box_color = (16, 185, 129) if pdata["is_registered"] else (56, 189, 248)
                cv2.rectangle(frame, (x1, y1), (x2, y2), box_color, 2)
                cv2.putText(
                    frame,
                    f"{pdata['name']} ({pdata['player_id']})",
                    (x1, max(20, y1 - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    box_color,
                    2,
                )

        if writer.isOpened():
            resized_frame = cv2.resize(frame, (frame_w, frame_h)) if (frame.shape[1], frame.shape[0]) != (frame_w, frame_h) else frame
            writer.write(resized_frame)

    cap.release()
    writer.release()

    if not tracked_performance:
        _cleanup_file(raw_out_path)
        return None

    last_sec = max((p["last_seen_sec"] for p in tracked_performance.values()), default=0.0)
    events.append({
        "label": "Drill Sequence End",
        "sec": round(float(last_sec), 1),
        "detail": f"{len(tracked_performance)} athlete(s) tracked",
    })

    annotated_video_path = _encode_browser_mp4(raw_out_path, final_out_path)

    # Calculate detailed drill stats via drill_analytics module
    leaderboard_players = []
    for canonical_id, pdata in tracked_performance.items():
        total_frames = max(1, pdata["last_frame"] - pdata["start_frame"])
        completion_time = round(total_frames / source_fps, 2)

        total_dist_meters = pdata["total_dist"]
        time_sec = max(0.1, completion_time)
        calc_speed_kmh = round((total_dist_meters / time_sec) * 3.6, 1)

        n_pos = pdata["n_pos"]
        if n_pos > 1:
            mean_x = pdata["sum_x"] / n_pos
            variance = max(0.0, (pdata["sum_x2"] / n_pos) - (mean_x * mean_x))
            lateral_disp = float(np.sqrt(variance))
        else:
            lateral_disp = 0.0

        frame_payload = {
            "player_id": pdata["player_id"],
            "team_id": pdata["group_id"],
            "completion_time_sec": completion_time,
            "target_bbox": pdata["bbox"],
            "shot_speed": calc_speed_kmh,
            "sprint_accel": calc_speed_kmh,
            "lateral_displacement_px": lateral_disp,
            "cone_hits": 0,
            "moving_towards_target": True,
        }

        player_group = pdata.get("group_id", "Group_Alpha")
        analytics_result = run_drill_analysis(drill_title, frame_payload, group_id=player_group) or {}

        ovr_score = analytics_result.get("score")
        if ovr_score is None:
            ovr_score = analytics_result.get("ovr_rating")

        sprint_speed = analytics_result.get("sprint_acceleration_rate")
        if sprint_speed is None:
            sprint_speed = calc_speed_kmh

        # Passing accuracy only exists for passing drills; never invent a default for other drills.
        pass_acc = analytics_result.get("passing_accuracy") if "pass" in str(drill_title).lower() else None
        player_params = build_player_parameters(sprint_speed, pass_acc, lateral_disp)

        leaderboard_players.append({
            "name": pdata["name"],
            "player_id": pdata["player_id"],
            "group_id": player_group,
            "zone": pdata["assigned_zone"],
            "avatar_crop": pdata["avatar_crop"],
            "video_crop": pdata["video_crop"],
            "is_registered": pdata["is_registered"],
            "reid_confidence": pdata["reid_confidence"],
            "completion_time": f"{completion_time}s",
            "raw_speed": sprint_speed,
            "raw_pass_acc": pass_acc,
            "speed": f"{sprint_speed} km/h" if pdata["is_registered"] else "🔒 Locked",
            "pass_acc": (f"{pass_acc}%" if pdata["is_registered"] else "🔒 Locked") if pass_acc is not None else None,
            "ovr_score": ovr_score,
            "parameters": player_params,
            "coach_feedback": analytics_result.get("coach_feedback", []),
        })

    ranked_players = sorted(
        leaderboard_players,
        key=lambda x: x["ovr_score"] if x["ovr_score"] is not None else -1,
        reverse=True,
    )

    for idx, player in enumerate(ranked_players):
        player["rank"] = idx + 1
        player["badge"] = "TOP PERFORMER" if idx == 0 else ("VERIFIED" if player["is_registered"] else "UNVERIFIED")

    return {
        "drill_name": drill_title,
        "date": datetime.now().strftime("%B %d, %Y"),
        "active_zones": list(DRILL_ZONES.keys()),
        "players": ranked_players,
        "events": events,
        "annotated_video_path": annotated_video_path,
    }


# --- CLI ENTRY POINT ---
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--video", type=str, required=True)
    parser.add_argument("--drill", type=str, default="dribble_and_pass")
    parser.add_argument("--group_id", type=str, default="Group_Alpha")
    parser.add_argument("--roster_json", type=str, required=True)

    args = parser.parse_args()

    active_roster_db = json.loads(args.roster_json)

    results = process_drill_and_match_leaderboard(
        video_path=args.video,
        registered_players_db=active_roster_db,
        group_id=args.group_id,
        drill_title=args.drill,
    )
    print(json.dumps(results))