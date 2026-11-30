# Campus League (J-SPORTS) - guide for Claude Code

Read this first. Keep it short and correct; update it when the project changes.

## What this app is
An academy / school sports platform. Students check in with an attire photo, upload drill videos,
and get an AI scorecard (FIFA-style card), leaderboard and daily report. Coaches and admins have
their own tabs (coach portfolio, futsal booking, trials/payments, ads). Players are children, so
privacy matters: never commit photos, videos or keys.

## Architecture
- Frontend: React + Vite in `src/`, Tailwind via CDN (`index.html`). API address = build-time env
  var `VITE_API_BASE_URL` (falls back to http://localhost:8000).
- Backend (FastAPI): `server.py`, started by the `Dockerfile` (`uvicorn server:app_asgi`, port 10000 on Render).
- Video analysis
  - Dribbling / cone drills: `dribble_analysis.py` (ball + ankles + cones). Scores and PASS/FAIL rules live in
    `drill_analytics.py` (`analyze_dribbling_session`, `evaluate_dribbling_rules`).
  - Other drills (passing, group drills): `analytics_engine.py` (+ `drill_analytics.py` for scoring).
  - `server.py` picks the engine with `is_dribbling_drill(drill_id)`; dribbling runs as a background job:
    `POST /api/upload-drill` -> `{status: "processing", job_id}` -> `GET /api/drill-result/{job_id}`.
- Data: Firestore (`scorecards`, `daily_reports`, `leaderboards`, `leaderboard`, `users`, ...).
  SQLite `practice_intel.db` is local only; Render's free disk is wiped on restart.

## Legacy / duplicate files (check what imports them before deleting)
`upload_server.py` (Flask), `live_scouting_engine.py`, `coaching_engine.py`, `generate_analytics.py`,
`cloud_sync.py`. The long-term plan is one backend and one engine per drill family.

## Rules (important)
1. NEVER invent numbers. If something was not measured, return null / "NOT MEASURED" and show "--".
   No default scores (88, 85, 75...), no placeholder ratings, no success message after a failure.
2. A drill shows only the metrics it really measures. Dribbling drills must not show shooting or
   passing accuracy.
3. The LLM may write words about measured numbers; it must never create numbers.
4. Never commit secrets (`serviceAccountKey.json`, `firebase_credentials.json`, `.env`) or media
   (`uploads/`, `videos/`, player photos). If a key is ever pasted anywhere, rotate it.
5. Commit before big edits. Keep changes small and show the diff.

## Commands
- Backend checks: `python -m py_compile server.py drill_analytics.py dribble_analysis.py analytics_engine.py`
- Tests: `python -m pytest tests -q`
- Frontend: `npm run dev` / `npm run build`
- Analyse a clip on your own machine (does not publish):
  `python3 dribble_analysis.py --video clip.mov --drill_name ft_foot_outside_cut --start_sec 10 --end_sec 90 --publish none --out result.json`
- Check cone positions on a frame: add `--cone_preview cones.jpg --preview_at 40 --preview_only`

## Things to know
- `DEFAULT_CONES` in `dribble_analysis.py` are pixel positions for ONE camera position. The camera must be
  steady; frames where it moved are skipped. Re-measure and pass `--cones "x,y;x,y;..."` for a new setup.
- Foot used (left/right) is indicative from a side-on camera. Which part of the foot touched the ball is not measured.
- Contact time in milliseconds cannot be measured at 30 fps.
- Pace thresholds in `drill_analytics.py` (`DRIBBLE_PACE_*`, `DRIBBLE_*`) are placeholders to tune with coaches.
- Video analysis loads two YOLO models: it needs a machine with at least 2 GB of memory (Render free = 512 MB is too small).
- The app has NOT been run against real YOLO output in these tests: only simulated detections.

## To confirm (fill in)
- Which Render service serves the frontend and which serves the API (URLs seen: campus-league-app,
  campus-league-7sfl, campus-league-mmo7). What `VITE_API_BASE_URL` is set to in each environment.
- Firestore security rules and indexes (`scorecards` needs `playerId` queries).
