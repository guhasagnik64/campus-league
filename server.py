import os
import shutil
import tempfile
import sqlite3
import json
import sys
import time
import uuid
import threading
import subprocess
import socketio
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel
from analytics_engine import process_drill_and_match_leaderboard

# =====================================================================
# SOCKET.IO REAL-TIME ENGINE
# =====================================================================
sio = socketio.AsyncServer(
    async_mode='asgi',
    cors_allowed_origins='*'
)

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Wrap FastAPI app with Socket.IO ASGI App
app_asgi = socketio.ASGIApp(sio, app)

@sio.event
async def connect(sid, environ):
    print(f"⚡ [SOCKET CONNECTED] Client Attached: {sid}")

@sio.event
async def disconnect(sid):
    print(f"❌ [SOCKET DISCONNECTED] Client Detached: {sid}")


# =====================================================================
# DATABASE MIGRATION & INITIALIZATION
# =====================================================================
def init_db():
    """Ensures practice_intel.db tables exist on backend startup."""
    conn = sqlite3.connect('practice_intel.db')
    cursor = conn.cursor()

    # 1. Individual Drill Log Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS drill_performances (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            player_id TEXT NOT NULL,
            group_id TEXT DEFAULT 'Group_Alpha',
            drill_type TEXT NOT NULL,
            sprint_accel REAL,
            pass_accuracy REAL,
            control_precision REAL,
            drill_score REAL NOT NULL,
            session_date DATE DEFAULT CURRENT_DATE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # 2. Daily Group & Player Summary Table (for Daily Reports UI)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS daily_player_summaries (
            player_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            session_date DATE NOT NULL,
            total_drills_completed INTEGER DEFAULT 0,
            daily_avg_ovr REAL DEFAULT 0.0,
            drills_summary_json TEXT,
            PRIMARY KEY (player_id, group_id, session_date)
        )
    """)

    conn.commit()
    conn.close()

# Run database setup immediately
init_db()

# In-memory store for registered kit profiles and telemetry rankings
REGISTERED_PLAYERS_DB = {}
LEADERBOARD_CACHE = []
GROUP_LEADERBOARD_CACHE = {}

ANNOTATED_DIR = os.path.join(tempfile.gettempdir(), "campus_league_annotated")
os.makedirs(ANNOTATED_DIR, exist_ok=True)


def _register_annotated_video(video_path: str | None) -> str | None:
    if not video_path or not os.path.isfile(video_path):
        return None
    base = os.path.basename(video_path)
    dest = os.path.join(ANNOTATED_DIR, base)
    if os.path.abspath(os.path.dirname(video_path)) != os.path.abspath(ANNOTATED_DIR):
        shutil.copy2(video_path, dest)
    return f"/api/annotated-video/{base}" if os.path.isfile(dest) else None


def _parse_numeric(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        cleaned = "".join(ch for ch in val if ch.isdigit() or ch == ".")
        if cleaned:
            try:
                return float(cleaned)
            except ValueError:
                return None
    return None


def _persist_drill_to_sqlite(
    player_id: str,
    group_id: str,
    drill_type: str,
    score,
    speed_val=None,
    pass_val=None,
):
    numeric_score = _parse_numeric(score)
    if numeric_score is None:
        return
    try:
        conn = sqlite3.connect('practice_intel.db')
        cursor = conn.cursor()
        active_group = group_id or 'Group_Alpha'
        cursor.execute(
            """
            INSERT INTO drill_performances
                (player_id, group_id, drill_type, sprint_accel, pass_accuracy, control_precision, drill_score)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                player_id,
                active_group,
                drill_type,
                _parse_numeric(speed_val),
                _parse_numeric(pass_val),
                None,
                numeric_score,
            ),
        )
        cursor.execute(
            """
            SELECT drill_type, drill_score
            FROM drill_performances
            WHERE player_id = ? AND group_id = ? AND session_date = CURRENT_DATE
            """,
            (player_id, active_group),
        )
        today_rows = cursor.fetchall()
        count = len(today_rows)
        avg_ovr = round(sum(float(r[1]) for r in today_rows) / count, 1) if count else 0.0
        summary_json = json.dumps([{"drill": r[0], "score": r[1]} for r in today_rows])

        cursor.execute(
            """
            INSERT INTO daily_player_summaries
                (player_id, group_id, session_date, total_drills_completed, daily_avg_ovr, drills_summary_json)
            VALUES (?, ?, CURRENT_DATE, ?, ?, ?)
            ON CONFLICT(player_id, group_id, session_date) DO UPDATE SET
                total_drills_completed = excluded.total_drills_completed,
                daily_avg_ovr = excluded.daily_avg_ovr,
                drills_summary_json = excluded.drills_summary_json
            """,
            (player_id, active_group, count, avg_ovr, summary_json),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"⚠️ [SQLITE PERSIST WARNING]: {e}", flush=True)


@app.get("/api/annotated-video/{filename}")
async def get_annotated_video(filename: str):
    safe_name = os.path.basename(filename)
    full_path = os.path.join(ANNOTATED_DIR, safe_name)
    if not os.path.isfile(full_path):
        raise HTTPException(status_code=404, detail="Annotated video not found")
    return FileResponse(full_path, media_type="video/mp4")


class DrillPayload(BaseModel):
    video_filename: str | None = None
    drill_type: str | None = None
    player_name: str | None = None
    coach_id: str | None = None
    kit_details: dict | None = None
    player_visual_ids: list[str] | None = None
    group_id: str | None = None

# =====================================================================
# INTAKE MEMORY PURGE UTILITY
# =====================================================================
def reset_session_intake(player_id="SA"):
    """Removes the temporary calibration photo after analysis finishes."""
    intake_path = os.path.join("Known_players", f"{player_id}.jpg")
    if os.path.exists(intake_path):
        try:
            os.remove(intake_path)
            print(f"🧹 [SESSION CLOSED] Successfully purged intake photo: {intake_path}")
        except Exception as e:
            print(f"⚠️ [PURGE ERROR] Could not remove intake photo: {e}")

def _cleanup_temp_video(video_path: str | None):
    if video_path and os.path.exists(video_path):
        try:
            os.remove(video_path)
        except OSError:
            pass


def _record_players_to_leaderboard(
    players: list[dict],
    group_id: str,
    drill_type: str,
    drill_name: str,
    requested_player_id: str,
    requested_player_name: str,
):
    """Upserts all tracked players from video analysis into LEADERBOARD_CACHE and GROUP_LEADERBOARD_CACHE."""
    global LEADERBOARD_CACHE, GROUP_LEADERBOARD_CACHE

    is_pass_drill = "pass" in (drill_type or "").lower()
    active_group = group_id or "default_group"
    primary_entry = None

    for idx, p in enumerate(players):
        if not isinstance(p, dict):
            continue

        raw_pid = p.get("player_id")
        p_id = str(raw_pid) if raw_pid else (
            str(requested_player_id) if idx == 0 else f"Crop_{idx + 1:03d}"
        )

        default_name = (
            requested_player_name
            if p_id == str(requested_player_id)
            else f"Player #{idx + 1}"
        )
        p_name = p.get("name") or default_name
        p_score = p.get("ovr_score") if p.get("ovr_score") is not None else p.get("score")

        if p_score is None:
            continue

        entry = {
            "player_id": p_id,
            "name": p_name,
            "group_id": p.get("group_id") or active_group,
            "drill_type": drill_type,
            "drillName": drill_name,
            "ovr_score": p_score,
            "pass_accuracy": p.get("pass_acc") if is_pass_drill else None,
            "speed": p.get("speed"),
            "createdAt": "Just now",
        }

        LEADERBOARD_CACHE = [
            item for item in LEADERBOARD_CACHE
            if not (
                isinstance(item, dict)
                and item.get("player_id") == p_id
                and item.get("drillName") == drill_name
            )
        ]
        LEADERBOARD_CACHE.append(entry)

        group_entries = GROUP_LEADERBOARD_CACHE.setdefault(active_group, [])
        GROUP_LEADERBOARD_CACHE[active_group] = [
            item for item in group_entries
            if not (
                isinstance(item, dict)
                and item.get("player_id") == p_id
                and item.get("drillName") == drill_name
            )
        ]
        GROUP_LEADERBOARD_CACHE[active_group].append(entry)

        if p_id == str(requested_player_id) or primary_entry is None:
            primary_entry = entry

    return primary_entry


# =====================================================================
# DRILL ENGINE SELECTION + BACKGROUND ANALYSIS JOBS
# =====================================================================
DRILL_JOBS = {}                      # job_id -> {"status", "result", "message", "created"}
analysis_lock = threading.Semaphore(1)   # one video analysis at a time (each loads the AI models)
DRIBBLE_TIMEOUT_SEC = 40 * 60


def is_dribbling_drill(drill_id):
    """Cone / slalom / dribbling drills use the real ball-and-cone analysis (dribble_analysis.py).
    Pass drills stay on the original engine."""
    d = (drill_id or "").lower()
    if "pass" in d:
        return False
    return any(key in d for key in ("dribbl", "slalom", "outside_cut", "ft_foot", "cone"))


def _prune_jobs(keep=50):
    if len(DRILL_JOBS) > keep:
        for old_id in sorted(DRILL_JOBS, key=lambda j: DRILL_JOBS[j].get("created", 0))[:-keep]:
            DRILL_JOBS.pop(old_id, None)


def _run_dribble_job(job_id, video_path, drill_id, tenant_id, player_id, player_name):
    """Runs dribble_analysis.py and stores an honest result (complete / no_data / failed)."""
    out_path = os.path.join(tempfile.gettempdir(), f"dribble_{job_id}.json")
    cmd = [
        sys.executable, "dribble_analysis.py",
        "--video", video_path,
        "--drill_name", drill_id,
        "--tenant_id", tenant_id,
        "--entity_id", player_id,
        "--player", player_name,
        "--out", out_path,
    ]
    job = DRILL_JOBS[job_id]
    try:
        with analysis_lock:
            print(f"--> [DRIBBLE JOB {job_id}] started: {drill_id} for {player_id}", flush=True)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=DRIBBLE_TIMEOUT_SEC)
        if proc.stdout:
            print(proc.stdout[-4000:], flush=True)
        payload = None
        if os.path.exists(out_path):
            with open(out_path) as f:
                payload = json.load(f)
        if payload and payload.get("status") == "complete":
            result_data = payload["result"]
            if isinstance(result_data, dict):
                ann_url = _register_annotated_video(result_data.get("annotated_video_path"))
                if ann_url:
                    result_data["annotated_video_url"] = ann_url
                result_data.setdefault("events", [])
            job.update(status="complete", result=result_data)
            resolved_name = drill_id.replace("_", " ").title()
            if isinstance(result_data, dict) and isinstance(result_data.get("players"), list):
                _record_players_to_leaderboard(
                    players=result_data["players"],
                    group_id=tenant_id,
                    drill_type=drill_id,
                    drill_name=resolved_name,
                    requested_player_id=player_id,
                    requested_player_name=player_name,
                )
                primary_p = result_data["players"][0] if result_data["players"] else {}
                _persist_drill_to_sqlite(
                    player_id=player_id,
                    group_id=tenant_id,
                    drill_type=drill_id,
                    score=primary_p.get("ovr_score") or result_data.get("score"),
                    speed_val=primary_p.get("raw_speed") or primary_p.get("speed"),
                    pass_val=primary_p.get("raw_pass_acc") or primary_p.get("pass_acc"),
                )
            elif isinstance(result_data, dict):
                _record_players_to_leaderboard(
                    players=[{
                        "player_id": player_id,
                        "name": player_name,
                        "ovr_score": result_data.get("score") or result_data.get("ovr_score"),
                        "speed": result_data.get("speed"),
                    }],
                    group_id=tenant_id,
                    drill_type=drill_id,
                    drill_name=resolved_name,
                    requested_player_id=player_id,
                    requested_player_name=player_name,
                )
                _persist_drill_to_sqlite(
                    player_id=player_id,
                    group_id=tenant_id,
                    drill_type=drill_id,
                    score=result_data.get("score") or result_data.get("ovr_score"),
                    speed_val=result_data.get("speed"),
                    pass_val=result_data.get("pass_accuracy"),
                )
        elif payload and payload.get("status") == "no_data":
            job.update(status="no_data", message=payload.get("message", "No dribbling was detected."))
        elif payload and payload.get("status") == "failed":
            job.update(status="failed", message=payload.get("error", "Analysis failed."))
        else:
            hint = " (the process was killed, usually out of memory)" if proc.returncode == -9 else ""
            print(f"[DRIBBLE JOB {job_id}] no result file, exit code {proc.returncode}: {proc.stderr[-2000:]}", flush=True)
            job.update(status="failed", message=f"Analysis stopped unexpectedly{hint}.")
    except subprocess.TimeoutExpired:
        job.update(status="failed", message="Analysis took too long and was stopped.")
    except Exception as err:
        print(f"[DRIBBLE JOB {job_id}] error: {err}", flush=True)
        job.update(status="failed", message=f"Analysis error: {err}")
    finally:
        _cleanup_temp_video(video_path)
        if os.path.exists(out_path):
            try:
                os.remove(out_path)
            except OSError:
                pass


# =====================================================================
# /api/upload-drill & /api/upload-analysis ENDPOINTS:
# =====================================================================
@app.post("/api/upload-drill")
@app.post("/api/upload-analysis")
async def upload_analysis(
    file: UploadFile = File(...),
    drillType: str = Form("inside_outside_touch_moving"),
    drillName: str | None = Form(None),
    playerName: str = Form("Sagnik Guha"),
    playerId: str = Form("user_1793429157605"),
    groupId: str = Form("default_facility")
):
    global LEADERBOARD_CACHE, GROUP_LEADERBOARD_CACHE
    video_path = None
    keep_video = False   # a background job deletes the video itself when it finishes
    try:
        temp_dir = tempfile.gettempdir()
        safe_name = f"{uuid.uuid4().hex[:8]}_{os.path.basename(file.filename or 'drill_upload.mp4')}"
        video_path = os.path.join(temp_dir, safe_name)

        with open(video_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        resolved_drill_name = drillName or drillType.replace("_", " ").title()
        print(f"--> [UPLOAD] {video_path} for drill: {drillType}, player: {playerId}", flush=True)

        # ---- Dribbling / cone drills: real ball, foot and cone analysis, run as a background job ----
        if is_dribbling_drill(drillType):
            job_id = uuid.uuid4().hex[:12]
            DRILL_JOBS[job_id] = {"status": "processing", "created": time.time()}
            _prune_jobs()
            keep_video = True
            threading.Thread(
                target=_run_dribble_job,
                args=(job_id, video_path, drillType, groupId, playerId, playerName),
                daemon=True,
            ).start()
            return {
                "success": True,
                "status": "processing",
                "job_id": job_id,
                "drill_type": drillType,
                "drill_name": resolved_drill_name,
                "message": "Video received. Analysis is running."
            }

        # ---- Other drills: original engine, told which drill it is analysing and which player ----
        results = process_drill_and_match_leaderboard(
            video_path=video_path,
            registered_players_db=REGISTERED_PLAYERS_DB,
            player_visual_ids=[playerId],
            group_id=groupId,
            drill_title=drillType,
            target_player_id=playerId
        )

        players = results.get("players") if isinstance(results, dict) else None
        if not players:
            return {
                "success": False,
                "status": "no_data",
                "message": "No player could be tracked in this video, so no results were produced.",
                "drill_type": drillType,
                "drill_name": resolved_drill_name
            }

        matched = next((p for p in players if str(p.get("player_id")) == str(playerId)), None)
        top_player = matched or players[0]

        score = top_player.get("ovr_score")
        raw_speed = top_player.get("raw_speed")
        display_metrics = []
        if raw_speed is not None:
            display_metrics.append({"label": "Speed (estimated)", "value": f"{raw_speed} km/h"})
        if "pass" in drillType.lower() and top_player.get("raw_pass_acc") is not None:
            display_metrics.append({"label": "Pass accuracy", "value": f"{top_player['raw_pass_acc']}%"})

        primary_entry = _record_players_to_leaderboard(
            players=players,
            group_id=groupId,
            drill_type=drillType,
            drill_name=resolved_drill_name,
            requested_player_id=playerId,
            requested_player_name=playerName,
        )

        _persist_drill_to_sqlite(
            player_id=playerId,
            group_id=groupId,
            drill_type=drillType,
            score=score,
            speed_val=raw_speed,
            pass_val=top_player.get("raw_pass_acc") if "pass" in drillType.lower() else None,
        )

        annotated_video_url = _register_annotated_video(
            results.get("annotated_video_path") if isinstance(results, dict) else None
        )
        events = results.get("events", []) if isinstance(results, dict) else []

        scorecard_entry = primary_entry or {
            "player_id": playerId,
            "name": playerName,
            "drillName": resolved_drill_name,
            "ovr_score": score,
            "pass_accuracy": top_player.get("pass_acc") if "pass" in drillType.lower() else None,
            "speed": top_player.get("speed"),
            "createdAt": "Just now"
        }

        return {
            "success": True,
            "status": "complete",
            "message": "Video analysed",
            "analytics": results,
            "scorecard": scorecard_entry,
            "result": {
                "drill_type": drillType,
                "drill_name": resolved_drill_name,
                "player_id": playerId,
                "player_name": playerName,
                "score": score,
                "display_metrics": display_metrics,
                "rule_evaluations": [],
                "coach_feedback": top_player.get("coach_feedback", []),
                "events": events,
                "annotated_video_url": annotated_video_url,
                "reliability": "normal",
                "identity_confirmed": matched is not None,
                "tracking": {"players_tracked": len(players)}
            }
        }
    except Exception as e:
        print(f"⚠️ [UPLOAD-ANALYSIS ERROR]: {e}", flush=True)
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if not keep_video:
            _cleanup_temp_video(video_path)


@app.get("/api/drill-result/{job_id}")
async def drill_result(job_id: str):
    job = DRILL_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Result not found (the server may have restarted). Upload the video again.")
    return {k: v for k, v in job.items() if k != "created"} | {"job_id": job_id}


# 1. Attire / Kit Profile Registration
@app.post("/api/upload")
@app.post("/api/register-face")
async def register_face(
    file: UploadFile = File(None),
    student_name: str = Form(None),
    player_name: str = Form(None),
    coach_id: str = Form(None),
    tenant_id: str = Query(None)
):
    try:
        active_name = student_name or player_name or tenant_id or "Guest_Player"
        print(f"--> Registering kit/attire reference for player: {active_name}")

        saved_path = None
        if file:
            temp_dir = tempfile.gettempdir()
            saved_path = os.path.join(temp_dir, f"attire_{active_name}_{file.filename}")
            with open(saved_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)

        REGISTERED_PLAYERS_DB[active_name] = {
            "player_id": active_name,
            "player_name": active_name,
            "image_path": saved_path,
            "coach_id": coach_id,
            "tenant_id": tenant_id
        }

        return {
            "success": True,
            "status": "success",
            "message": f"Kit profile bound to {active_name}",
            "file_path": saved_path
        }
    except Exception as e:
        print(f"Attire registration error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/register-player-photo")
async def register_player_photo(
    file: UploadFile = File(...),
    player_id: str = Form(...),
    player_name: str = Form(None),
    group_id: str = Form(None)
):
    try:
        print(f"--> Registering visual photo embedding for Player ID: {player_id}")
        temp_dir = tempfile.gettempdir()
        saved_path = os.path.join(temp_dir, f"photo_{player_id}_{file.filename}")

        with open(saved_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        REGISTERED_PLAYERS_DB[player_id] = {
            "player_id": player_id,
            "player_name": player_name or player_id,
            "image_path": saved_path,
            "group_id": group_id
        }

        return {
            "success": True,
            "status": "success",
            "message": f"Photo registered successfully for {player_id}",
            "player_id": player_id,
            "file_path": saved_path
        }
    except Exception as e:
        print(f"Photo registration error: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# 2. Process Drill Video & Return Real CV Metrics
@app.post("/api/process-video")
async def process_video(
    file: UploadFile = File(None),
    drillType: str = Form("3_player_side_swap"),
    playerName: str = Form("Arin"),
    playerId: str | None = Form(None),
    coachId: str = Form("Coach Tamal"),
    groupId: str = Form("default_group")
):
    global LEADERBOARD_CACHE, GROUP_LEADERBOARD_CACHE
    video_path = None
    try:
        temp_dir = tempfile.gettempdir()
        video_path = os.path.join(temp_dir, os.path.basename(file.filename)) if file and file.filename else "3_players_drill_1.mp4"

        if file:
            with open(video_path, "wb") as buffer:
                shutil.copyfileobj(file.file, buffer)

        print(f"--> Processing drill video: {video_path} for drill: {drillType}")

        # --- PASTE ROSTER MAPPING HERE ---
        roster_mapping = {
            "Crop_001": {"player_id": "P_001", "name": playerName},
            "Crop_002": {"player_id": "P_002", "name": "Rohan"},
            "Crop_003": {"player_id": "P_003", "name": "Karan"}
        }

        for crop_id, profile in roster_mapping.items():
            if crop_id not in REGISTERED_PLAYERS_DB:
                REGISTERED_PLAYERS_DB[crop_id] = profile
        # ---------------------------------

        visual_ids = list(roster_mapping.keys())

        results = process_drill_and_match_leaderboard(
            video_path=video_path,
            registered_players_db=REGISTERED_PLAYERS_DB,
            player_visual_ids=visual_ids,
            group_id=groupId,
            target_player_id=playerId # 👈 Ensure the user ID is explicitly forwarded here
        )

        # Extract player data dynamically and normalize scores
        raw_list = results.get("players", []) if isinstance(results, dict) and "players" in results else (results if isinstance(results, list) else [results])

        player_map = {p.get("player_id", f"player_{idx}"): p for idx, p in enumerate(LEADERBOARD_CACHE) if isinstance(p, dict)}

        for entry in raw_list:
            if isinstance(entry, dict):
                p_id = entry.get("player_id") or entry.get("name") or entry.get("id") or playerName
                entry["is_registered"] = True
                entry["player_id"] = p_id
                entry["name"] = entry.get("name") or p_id
                if "ovr_score" not in entry or entry["ovr_score"] == 0:
                    entry["ovr_score"] = entry.get("score", 78)
                player_map[p_id] = entry

        LEADERBOARD_CACHE = list(player_map.values())
        target_group = groupId or "default_group"
        GROUP_LEADERBOARD_CACHE[target_group] = LEADERBOARD_CACHE

        await sio.emit('ui_telemetry_broadcast', {
            "player_id": playerName,
            "drill_type": drillType,
            "analytics": results
        })

        return {
            "success": True,
            "status": "success",
            "analytics": results,
            "data": results,
            "group_id": target_group
        }
    except Exception as e:
        print(f"Processing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        if file:
            _cleanup_temp_video(video_path)

# 3. Leaderboard Endpoint
@app.get("/api/leaderboard")
async def get_leaderboard(group_id: str | None = Query(None)):
    if group_id:
        group_data = GROUP_LEADERBOARD_CACHE.get(group_id, [])
        return {"success": True, "group_id": group_id, "leaderboard": group_data}
    return {"success": True, "leaderboard": LEADERBOARD_CACHE, "groups": GROUP_LEADERBOARD_CACHE}

# 4. Daily Player Summary Endpoint
@app.get("/api/player-summary/{player_id}")
async def get_player_summary(player_id: str):
    try:
        conn = sqlite3.connect('practice_intel.db')
        cursor = conn.cursor()

        cursor.execute("""
            SELECT session_date, group_id, total_drills_completed, daily_avg_ovr, drills_summary_json
            FROM daily_player_summaries
            WHERE player_id = ?
            ORDER BY session_date DESC
        """, (player_id,))

        rows = cursor.fetchall()
        conn.close()

        reports = []
        for row in rows:
            reports.append({
                "session_date": row[0],
                "group_id": row[1],
                "total_drills_completed": row[2],
                "daily_avg_ovr": row[3],
                "drills": json.loads(row[4]) if row[4] else []
            })

        return {"success": True, "player_id": player_id, "daily_reports": reports}
    except Exception as e:
        print(f"Error fetching player summary: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# 5. Frontend Endpoint Aliases
@app.get("/api/v1/league/leaderboard")
async def get_league_leaderboard(type: str = "global", group_id: str | None = Query(None)):
    if group_id:
        return GROUP_LEADERBOARD_CACHE.get(group_id, [])
    if LEADERBOARD_CACHE:
        return LEADERBOARD_CACHE
    return []

@app.get("/api/v1/reports/latest")
async def get_latest_report():
    if LEADERBOARD_CACHE:
        return LEADERBOARD_CACHE[-1]
    return {}

# 6. Player Private Scorecard Endpoint (Fixes 404 Error in PlayerProfileScorecard)
@app.get("/api/v1/players/{player_id}/scorecard")
@app.get("/api/players/{player_id}/scorecard")
async def get_player_scorecard(player_id: str):
    # Find matching player in cache or fallback to default scorecard payload
    matched_player = None
    for item in LEADERBOARD_CACHE:
        if isinstance(item, dict) and item.get("player_id") == player_id:
            matched_player = item
            break

    if not matched_player:
        return {
            "success": True,
            "has_data": False,
            "player_id": player_id,
            "scorecard": None,
            "recent_drills": LEADERBOARD_CACHE[-5:] if LEADERBOARD_CACHE else []
        }

    ovr = matched_player.get("ovr_score")
    return {
        "success": True,
        "has_data": True,
        "player_id": player_id,
        "player_name": matched_player.get("name", player_id),
        "overall_rating": ovr,
        "top_speed": matched_player.get("speed"),
        "technical_score": f"{ovr} / 100" if ovr is not None else None,
        "pass_accuracy": matched_player.get("pass_acc"),
        "scorecard": matched_player,
        "recent_drills": LEADERBOARD_CACHE[-5:] if LEADERBOARD_CACHE else []
    }

# =====================================================================
# FRONTEND STATIC FILES & SPA ROUTING FALLBACK
# =====================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DIST_DIR = os.path.join(BASE_DIR, "dist")

assets_dir = os.path.join(DIST_DIR, "assets")
if os.path.exists(assets_dir):
    app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

@app.get("/")
async def serve_root():
    index_path = os.path.join(DIST_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"status": "Backend is running, but frontend build (dist/index.html) was not found."}

@app.get("/{full_path:path}")
async def catch_all(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")

    file_path = os.path.join(DIST_DIR, full_path)
    if os.path.exists(file_path) and os.path.isfile(file_path):
        return FileResponse(file_path)

    index_path = os.path.join(DIST_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)

    return {"status": "Frontend build not found"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app_asgi", host="127.0.0.1", port=8000, reload=True)