import hashlib
import io
import random
import time
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from openpyxl import Workbook

import config
from db import get_db, init_db
from seed_levels import seed_if_empty

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
init_db()
seed_if_empty()

TRACK_FINAL_QUESTION_IDS = {
    1: 10,
}
BOSS_INTRO_SECONDS = 10


def now() -> float:
    return time.time()


def hash_answer(text: str) -> str:
    return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()


def get_state(db):
    return db.execute("SELECT * FROM game_state WHERE id = 1").fetchone()


def get_player(db):
    pid = session.get("pid")
    if not pid:
        return None
    return db.execute("SELECT * FROM players WHERE id = ?", (pid,)).fetchone()


def get_total_levels(db, track_id: int) -> int:
    return db.execute("SELECT COUNT(*) FROM levels WHERE track_id = ?", (track_id,)).fetchone()[0]


def get_track_name(db, track_id: int) -> str:
    row = db.execute("SELECT name FROM tracks WHERE id = ?", (track_id,)).fetchone()
    return row["name"] if row else f"Level {track_id}"


def get_tracks(db):
    rows = db.execute(
        """SELECT t.id AS track_id, t.name, COUNT(l.id) AS question_count,
                  SUM(CASE WHEN l.hint_text IS NOT NULL AND TRIM(l.hint_text) != '' THEN 1 ELSE 0 END)
                      AS questions_with_hints
           FROM tracks t
           LEFT JOIN levels l ON l.track_id = t.id
           GROUP BY t.id, t.name
           ORDER BY t.id"""
    ).fetchall()
    return [
        {
            "id": row["track_id"],
            "name": row["name"],
            "question_count": row["question_count"],
            "hints_available": row["questions_with_hints"] > 0,
        }
        for row in rows
    ]


def get_question_number(db, track_id: int, level_id: int) -> int:
    return db.execute(
        "SELECT COUNT(*) FROM levels WHERE track_id = ? AND id <= ?",
        (track_id, level_id),
    ).fetchone()[0]


def backfill_running_question_orders():
    db = get_db()
    try:
        state = get_state(db)
        if state["status"] != "running":
            return

        track_id = state["selected_track"]
        level_ids = [
            row["id"]
            for row in db.execute(
                "SELECT id FROM levels WHERE track_id = ? ORDER BY id",
                (track_id,),
            ).fetchall()
        ]
        if not level_ids:
            return

        players = db.execute("SELECT id, current_level FROM players").fetchall()
        for player in players:
            if db.execute(
                "SELECT 1 FROM player_questions WHERE player_id = ? LIMIT 1",
                (player["id"],),
            ).fetchone():
                continue
            current_index = (
                level_ids.index(player["current_level"]) + 1
                if player["current_level"] in level_ids
                else 1
            )
            for question_order, level_id in enumerate(level_ids, start=1):
                db.execute(
                    """INSERT INTO player_questions (player_id, question_order, level_id)
                       VALUES (?, ?, ?)""",
                    (player["id"], question_order, level_id),
                )
            db.execute(
                "UPDATE players SET current_level = ? WHERE id = ?",
                (current_index, player["id"]),
            )
    finally:
        db.close()


backfill_running_question_orders()


# ---------------------------------------------------------------------------
# Player Pages
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    db = get_db()
    st = get_state(db)
    p = get_player(db)
    if st["status"] == "finished":
        return redirect(url_for("leaderboard_page"))
    if p:
        if st["status"] == "running":
            return redirect(url_for("level_page"))
        return redirect(url_for("lobby_page"))
    return render_template("join.html", max_players=config.MAX_PLAYERS, status=st["status"])


@app.get("/lobby")
def lobby_page():
    db = get_db()
    st = get_state(db)
    if st["status"] == "finished":
        return redirect(url_for("leaderboard_page"))
    p = get_player(db)
    if not p:
        session.pop("pid", None)
        return redirect(url_for("index"))
    if st["status"] == "running":
        return redirect(url_for("level_page"))
    return render_template(
        "lobby.html",
        player_name=p["name"],
        max_players=config.MAX_PLAYERS,
    )


@app.get("/level")
def level_page():
    db = get_db()
    st = get_state(db)
    if st["status"] == "finished":
        return redirect(url_for("leaderboard_page"))
    p = get_player(db)
    if not p:
        session.pop("pid", None)
        return redirect(url_for("index"))
    if st["status"] == "lobby":
        return redirect(url_for("lobby_page"))
    if p["finish_time"] is not None:
        return redirect(url_for("leaderboard_page"))
    if st["started_at"] and st["started_at"] > now():
        return render_template(
            "boss_intro.html",
            start_delay_ms=max(0, round((st["started_at"] - now()) * 1000)),
        )

    track_id = st["selected_track"]
    assignment = db.execute(
        """SELECT level_id FROM player_questions
           WHERE player_id = ? AND question_order = ?""",
        (p["id"], p["current_level"]),
    ).fetchone()
    if not assignment:
        return redirect(url_for("leaderboard_page"))
    lvl = db.execute(
        "SELECT * FROM levels WHERE id = ? AND track_id = ?",
        (assignment["level_id"], track_id),
    ).fetchone()
    if not lvl:
        return redirect(url_for("leaderboard_page"))

    total_levels = get_total_levels(db, track_id)
    question_number = p["current_level"]
    source_question_number = get_question_number(db, track_id, lvl["id"])
    revealed_hints = session.get("hints", [])
    hint_text = lvl["hint_text"] if lvl["id"] in revealed_hints else None
    template_name = lvl["template"] or "level.html"

    return render_template(
        template_name,
        player=p,
        level=lvl,
        track_name=get_track_name(db, track_id),
        question_number=question_number,
        source_question_number=source_question_number,
        total_levels=total_levels,
        hint_text=hint_text,
        hints_available=bool(lvl["hint_text"]),
        hints_enabled=bool(st["hints_enabled"]),
        submissions_enabled=bool(st["submissions_enabled"]),
    )


@app.get("/leaderboard")
def leaderboard_page():
    return render_template("leaderboard.html")


# ---------------------------------------------------------------------------
# Player APIs
# ---------------------------------------------------------------------------

@app.post("/api/join")
def api_join():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()[:30]
    if not name:
        return jsonify(error="Enter a name"), 400

    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        if get_state(db)["status"] != "lobby":
            db.execute("ROLLBACK")
            return jsonify(error="Game already started"), 403
        if db.execute("SELECT COUNT(*) FROM players").fetchone()[0] >= config.MAX_PLAYERS:
            db.execute("ROLLBACK")
            return jsonify(error="Game is full"), 403
        if db.execute("SELECT 1 FROM players WHERE LOWER(name) = LOWER(?)", (name,)).fetchone():
            db.execute("ROLLBACK")
            return jsonify(error="Name taken"), 409
        cur = db.execute("INSERT INTO players (name) VALUES (?)", (name,))
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise

    session["pid"] = cur.lastrowid
    session["hints"] = []
    return jsonify(ok=True, name=name)


@app.get("/api/lobby")
def api_lobby():
    db = get_db()
    st = get_state(db)
    p = get_player(db)
    rows = db.execute("SELECT name FROM players ORDER BY id ASC").fetchall()
    return jsonify(
        status=st["status"],
        player_count=len(rows),
        max_players=config.MAX_PLAYERS,
        players=[r["name"] for r in rows],
        me_exists=p is not None,
    )


@app.post("/api/submit")
def api_submit():
    db = get_db()
    p = get_player(db)
    st = get_state(db)
    if not p or st["status"] != "running" or p["finish_time"] is not None:
        return jsonify(error="Game has not started"), 403
    if st["started_at"] and now() < st["started_at"]:
        return jsonify(error="The game is starting"), 403
    if not st["submissions_enabled"]:
        return jsonify(error="Answer submissions are paused by the host"), 403

    t = now()
    if t - p["last_attempt_at"] < config.RATE_LIMIT_SECONDS:
        return jsonify(error="Slow down"), 429

    db.execute("UPDATE players SET last_attempt_at = ? WHERE id = ?", (t, p["id"]))

    data = request.get_json(silent=True) or {}
    answer = (data.get("answer") or "")[:100]
    lvl = db.execute(
        """SELECT l.* FROM player_questions pq
           JOIN levels l ON l.id = pq.level_id
           WHERE pq.player_id = ? AND pq.question_order = ? AND l.track_id = ?""",
        (p["id"], p["current_level"], st["selected_track"]),
    ).fetchone()
    if not lvl:
        return jsonify(error="Level not found"), 404

    ok = hash_answer(answer) == lvl["answer_hash"]
    attempt_num = (
        db.execute(
            "SELECT COUNT(*) FROM submissions WHERE player_id = ? AND level_id = ?",
            (p["id"], lvl["id"]),
        ).fetchone()[0]
        + 1
    )
    db.execute(
        "INSERT INTO submissions (player_id, level_id, attempt_number, submitted_at, is_correct) VALUES (?, ?, ?, ?, ?)",
        (p["id"], lvl["id"], attempt_num, t, int(ok)),
    )

    if not ok:
        return jsonify(correct=False, message="Wrong, try again.")

    total_levels = get_total_levels(db, st["selected_track"])
    if p["current_level"] >= total_levels:
        db.execute(
            "UPDATE players SET finish_time = ?, level_reached_at = ? WHERE id = ?",
            (t, t, p["id"]),
        )
        return jsonify(correct=True, finished=True)

    db.execute(
        "UPDATE players SET current_level = current_level + 1, level_reached_at = ? WHERE id = ?",
        (t, p["id"]),
    )
    return jsonify(correct=True, finished=False)


@app.post("/api/hint")
def api_hint():
    db = get_db()
    p = get_player(db)
    st = get_state(db)
    if not p or st["status"] != "running" or p["finish_time"] is not None:
        return jsonify(error="Game is not active"), 403
    lvl = db.execute(
        """SELECT l.id, l.hint_text FROM player_questions pq
           JOIN levels l ON l.id = pq.level_id
           WHERE pq.player_id = ? AND pq.question_order = ? AND l.track_id = ?""",
        (p["id"], p["current_level"], st["selected_track"]),
    ).fetchone()
    if not lvl:
        return jsonify(error="Level not found"), 404
    if not lvl["hint_text"]:
        return jsonify(error="Hints are not available for this question"), 403
    if not st["hints_enabled"]:
        return jsonify(error="Hints are paused by the host"), 403

    hints = list(session.get("hints", []))
    hints_used = p["hints_used"]
    if lvl["id"] not in hints:
        hints.append(lvl["id"])
        session["hints"] = hints
        hints_used += 1
        db.execute("UPDATE players SET hints_used = ? WHERE id = ?", (hints_used, p["id"]))

    return jsonify(hint=lvl["hint_text"], hints_used=hints_used)


@app.get("/api/leaderboard")
def api_leaderboard():
    db = get_db()
    st = get_state(db)
    track_id = st["selected_track"]
    total_levels = get_total_levels(db, track_id)
    started_at = st["started_at"]

    rows = db.execute(
        """SELECT p.id, p.name, p.current_level,
                  p.level_reached_at, p.finish_time, p.hints_used
           FROM players p
           ORDER BY
               (p.finish_time IS NOT NULL) DESC,
               p.current_level DESC,
               COALESCE(p.finish_time, p.level_reached_at, 9e18) ASC,
               p.id ASC"""
    ).fetchall()

    players = []
    for idx, r in enumerate(rows, start=1):
        ref_time = r["finish_time"] or r["level_reached_at"]
        elapsed = (ref_time - started_at) if (started_at and ref_time) else None
        players.append(
            {
                "rank": idx,
                "name": r["name"],
                "current_level": r["current_level"],
                "finished": r["finish_time"] is not None,
                "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
                "hints_used": r["hints_used"],
            }
        )

    return jsonify(
        status=st["status"],
        started_at=started_at,
        total_levels=total_levels,
        selected_track=track_id,
        selected_track_name=get_track_name(db, track_id),
        hints_enabled=bool(st["hints_enabled"]),
        submissions_enabled=bool(st["submissions_enabled"]),
        players=players,
    )


# ---------------------------------------------------------------------------
# Admin Pages & APIs
# ---------------------------------------------------------------------------

@app.get("/admin")
def admin_page():
    is_admin = bool(session.get("admin"))
    tracks = []
    selected_track = 1
    has_playable_tracks = False
    if is_admin:
        db = get_db()
        st = get_state(db)
        tracks = get_tracks(db)
        selected_track = st["selected_track"]
        has_playable_tracks = any(track["question_count"] for track in tracks)
    return render_template(
        "admin.html",
        is_admin=is_admin,
        tracks=tracks,
        selected_track=selected_track,
        has_playable_tracks=has_playable_tracks,
    )


@app.get("/admin/questions")
def admin_questions_page():
    if not require_admin():
        return redirect(url_for("admin_page"))
    db = get_db()
    tracks = get_tracks(db)
    db.close()
    return render_template("admin_questions.html", tracks=tracks)


@app.post("/admin/login")
def admin_login():
    data = request.get_json(silent=True) or {}
    password = data.get("password") or ""
    if password != config.ADMIN_PASSWORD:
        return jsonify(error="Invalid password"), 403
    session["admin"] = True
    return jsonify(ok=True)


@app.post("/admin/logout")
def admin_logout():
    session.pop("admin", None)
    return jsonify(ok=True)


def require_admin():
    if not session.get("admin"):
        return None
    return True


@app.post("/api/admin/tracks")
def admin_create_track():
    if not require_admin():
        return jsonify(error="Unauthorized"), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Level data must be a JSON object"), 400
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify(error="Level name is required"), 400
    if len(name) > 50:
        return jsonify(error="Level name must be 50 characters or fewer"), 400

    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute(
            "SELECT 1 FROM tracks WHERE name = ? COLLATE NOCASE",
            (name,),
        ).fetchone():
            db.execute("ROLLBACK")
            return jsonify(error="A level with that name already exists"), 409
        cursor = db.execute("INSERT INTO tracks (name) VALUES (?)", (name,))
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    return jsonify(ok=True, track={"id": cursor.lastrowid, "name": name})


@app.get("/api/admin/questions")
def admin_questions():
    if not require_admin():
        return jsonify(error="Unauthorized"), 403
    db = get_db()
    rows = db.execute(
        """SELECT l.id, l.track_id, t.name AS track_name, l.title, l.clue_text, l.hint_text
           FROM levels l
           JOIN tracks t ON t.id = l.track_id
           ORDER BY l.track_id, l.id"""
    ).fetchall()
    db.close()
    questions = [
        {
            "id": row["id"],
            "track_id": row["track_id"],
            "track_name": row["track_name"],
            "title": row["title"] or "",
            "question": row["clue_text"] or "",
            "hint": row["hint_text"] or "",
        }
        for row in rows
    ]
    return jsonify(questions=questions)


@app.post("/api/admin/questions")
def admin_create_question():
    if not require_admin():
        return jsonify(error="Unauthorized"), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Question data must be a JSON object"), 400

    try:
        track_id = int(data.get("track_id"))
    except (TypeError, ValueError):
        return jsonify(error="Choose a valid level"), 400
    question = str(data.get("question") or "").strip()
    answer = str(data.get("answer") or "").strip()
    hint = str(data.get("hint") or "").strip()
    title = str(data.get("title") or "").strip()
    if not question:
        return jsonify(error="Question is required"), 400
    if not answer:
        return jsonify(error="Answer is required"), 400

    db = get_db()
    try:
        track_name = get_track_name(db, track_id)
        if not db.execute("SELECT 1 FROM tracks WHERE id = ?", (track_id,)).fetchone():
            return jsonify(error="Choose a valid level"), 400
        db.execute("BEGIN IMMEDIATE")
        max_id = db.execute("SELECT COALESCE(MAX(id), 0) FROM levels").fetchone()[0]
        level_id = int(max_id) + 1
        if not title:
            title = f"{track_name} Question"
        db.execute(
            """INSERT INTO levels
               (id, track_id, title, clue_text, answer_hash, hint_text, template, asset)
               VALUES (?, ?, ?, ?, ?, ?, 'level.html', NULL)""",
            (level_id, track_id, title, question, hash_answer(answer), hint or None),
        )

        st = get_state(db)
        if st["status"] == "running" and st["selected_track"] == track_id:
            players = db.execute("SELECT id FROM players").fetchall()
            for player in players:
                assigned = db.execute(
                    "SELECT COUNT(*) FROM player_questions WHERE player_id = ?",
                    (player["id"],),
                ).fetchone()[0]
                db.execute(
                    """INSERT OR IGNORE INTO player_questions (player_id, question_order, level_id)
                       VALUES (?, ?, ?)""",
                    (player["id"], int(assigned) + 1, level_id),
                )
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
    return jsonify(ok=True, id=level_id)


@app.post("/api/admin/questions/update")
def admin_update_question():
    if not require_admin():
        return jsonify(error="Unauthorized"), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error="Question data must be a JSON object"), 400

    try:
        level_id = int(data.get("id"))
        track_id = int(data.get("track_id"))
    except (TypeError, ValueError):
        return jsonify(error="Choose a valid question and level"), 400
    question = str(data.get("question") or "").strip()
    answer = str(data.get("answer") or "").strip()
    hint = str(data.get("hint") or "").strip()
    title = str(data.get("title") or "").strip()
    if not question:
        return jsonify(error="Question is required"), 400

    db = get_db()
    if not db.execute("SELECT 1 FROM tracks WHERE id = ?", (track_id,)).fetchone():
        db.close()
        return jsonify(error="Choose a valid level"), 400
    existing = db.execute("SELECT id FROM levels WHERE id = ?", (level_id,)).fetchone()
    if not existing:
        db.close()
        return jsonify(error="Question not found"), 404
    st = get_state(db)
    if st["status"] == "running":
        current_track = db.execute(
            "SELECT track_id FROM levels WHERE id = ?", (level_id,)
        ).fetchone()
        if current_track and current_track["track_id"] != track_id:
            db.close()
            return jsonify(error="Cannot move a question while the game is running"), 400

    assignments = [
        "track_id = ?",
        "title = ?",
        "clue_text = ?",
        "hint_text = ?",
    ]
    values = [track_id, title or f"{get_track_name(db, track_id)} Question", question, hint or None]
    if answer:
        assignments.append("answer_hash = ?")
        values.append(hash_answer(answer))
    values.append(level_id)
    db.execute(
        f"UPDATE levels SET {', '.join(assignments)} WHERE id = ?",
        tuple(values),
    )
    db.close()
    return jsonify(ok=True)


@app.post("/api/admin/questions/delete")
def admin_delete_question():
    if not require_admin():
        return jsonify(error="Unauthorized"), 403
    data = request.get_json(silent=True) or {}
    try:
        level_id = int(data.get("id"))
    except (TypeError, ValueError):
        return jsonify(error="Choose a valid question"), 400

    db = get_db()
    st = get_state(db)
    if st["status"] == "running":
        db.close()
        return jsonify(error="Cannot delete questions while the game is running"), 400
    db.execute("DELETE FROM player_questions WHERE level_id = ?", (level_id,))
    db.execute("DELETE FROM submissions WHERE level_id = ?", (level_id,))
    db.execute("DELETE FROM levels WHERE id = ?", (level_id,))
    db.close()
    return jsonify(ok=True)


@app.get("/api/admin/status")
def admin_status():
    if not session.get("admin"):
        return jsonify(error="Unauthorized"), 403
    db = get_db()
    st = get_state(db)
    track_id = st["selected_track"]
    total_levels = get_total_levels(db, track_id)
    started_at = st["started_at"]

    rows = db.execute(
        """SELECT p.id, p.name, p.current_level,
                  p.level_reached_at, p.finish_time, p.hints_used,
                  COUNT(s.id) AS attempts
           FROM players p
           LEFT JOIN submissions s ON s.player_id = p.id
           GROUP BY p.id
           ORDER BY
               (p.finish_time IS NOT NULL) DESC,
               p.current_level DESC,
               COALESCE(p.finish_time, p.level_reached_at, 9e18) ASC,
               p.id ASC"""
    ).fetchall()

    players = []
    for r in rows:
        ref_time = r["finish_time"] or r["level_reached_at"]
        elapsed = (ref_time - started_at) if (started_at and ref_time) else None
        players.append(
            {
                "id": r["id"],
                "name": r["name"],
                "current_level": r["current_level"],
                "finished": r["finish_time"] is not None,
                "elapsed_seconds": round(elapsed, 1) if elapsed is not None else None,
                "hints_used": r["hints_used"],
                "attempts": r["attempts"],
            }
        )

    return jsonify(
        status=st["status"],
        started_at=started_at,
        min_players=config.MIN_PLAYERS,
        max_players=config.MAX_PLAYERS,
        total_levels=total_levels,
        selected_track=track_id,
        selected_track_name=get_track_name(db, track_id),
        tracks=get_tracks(db),
        hints_enabled=bool(st["hints_enabled"]),
        submissions_enabled=bool(st["submissions_enabled"]),
        players=players,
    )


@app.get("/admin/results.xlsx")
def admin_results():
    if not session.get("admin"):
        return jsonify(error="Unauthorized"), 403

    db = get_db()
    st = get_state(db)
    track_id = st["selected_track"]
    total_levels = get_total_levels(db, track_id)
    rows = db.execute(
        """SELECT p.name, p.current_level,
                  p.level_reached_at, p.finish_time, p.hints_used,
                  COUNT(s.id) AS attempts
           FROM players p
           LEFT JOIN submissions s ON s.player_id = p.id
           GROUP BY p.id
           ORDER BY
               (p.finish_time IS NOT NULL) DESC,
               p.current_level DESC,
               COALESCE(p.finish_time, p.level_reached_at, 9e18) ASC,
               p.id ASC"""
    ).fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Results"
    sheet.append(["Rank", "Player", "Progress", "Finished", "Elapsed seconds", "Hints used", "Attempts"])
    for rank, row in enumerate(rows, start=1):
        ref_time = row["finish_time"] or row["level_reached_at"]
        elapsed = (ref_time - st["started_at"]) if (st["started_at"] and ref_time) else None
        progress = "FINISHED" if row["finish_time"] is not None else f"Question {row['current_level']} / {total_levels}"
        player_name = row["name"]
        if player_name.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
            player_name = "'" + player_name
        sheet.append(
            [
                rank,
                player_name,
                progress,
                "Yes" if row["finish_time"] is not None else "No",
                round(elapsed, 1) if elapsed is not None else None,
                row["hints_used"],
                row["attempts"],
            ]
        )
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in {"A": 10, "B": 24, "C": 24, "D": 12, "E": 20, "F": 14, "G": 14}.items():
        sheet.column_dimensions[column].width = width

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        as_attachment=True,
        download_name="puzzlehunt-results.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@app.post("/admin/start")
def admin_start():
    if not session.get("admin"):
        return "", 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Start options must be a JSON object"), 400

    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        st = get_state(db)
        if st["status"] != "lobby":
            db.execute("ROLLBACK")
            return jsonify(error="The game can only be started from the lobby"), 400
        if db.execute("SELECT COUNT(*) FROM players").fetchone()[0] < config.MIN_PLAYERS:
            db.execute("ROLLBACK")
            return jsonify(error=f"Need at least {config.MIN_PLAYERS} players"), 400

        track_id = data.get("track_id", st["selected_track"])
        if type(track_id) is not int:
            db.execute("ROLLBACK")
            return jsonify(error="Choose a valid level"), 400
        if not db.execute("SELECT 1 FROM tracks WHERE id = ?", (track_id,)).fetchone():
            db.execute("ROLLBACK")
            return jsonify(error="Choose a valid level"), 400
        shuffle_questions = data.get("shuffle_questions", True)
        if type(shuffle_questions) is not bool:
            db.execute("ROLLBACK")
            return jsonify(error="shuffle_questions must be a boolean"), 400
        shuffle_questions = shuffle_questions and track_id == 1
        level_ids = [
            row["id"]
            for row in db.execute(
                "SELECT id FROM levels WHERE track_id = ? ORDER BY id",
                (track_id,),
            ).fetchall()
        ]
        if not level_ids:
            db.execute("ROLLBACK")
            return jsonify(error="Choose a level with at least one question"), 400

        final_question_id = TRACK_FINAL_QUESTION_IDS.get(track_id)
        if not shuffle_questions or final_question_id not in level_ids:
            final_question_id = None
        question_ids_to_assign = [level_id for level_id in level_ids if level_id != final_question_id]

        db.execute("DELETE FROM player_questions")
        players = db.execute("SELECT id FROM players ORDER BY id").fetchall()
        for player in players:
            player_question_ids = question_ids_to_assign.copy()
            if shuffle_questions:
                random.shuffle(player_question_ids)
            if final_question_id is not None:
                player_question_ids.append(final_question_id)
            for question_order, level_id in enumerate(player_question_ids, start=1):
                db.execute(
                    """INSERT INTO player_questions (player_id, question_order, level_id)
                       VALUES (?, ?, ?)""",
                    (player["id"], question_order, level_id),
                )
        db.execute(
            "UPDATE players SET current_level = 1, level_reached_at = NULL, finish_time = NULL"
        )
        started_at = now() + (BOSS_INTRO_SECONDS if track_id == 3 else 0)
        db.execute(
            "UPDATE game_state SET status = 'running', selected_track = ?, started_at = ? WHERE id = 1",
            (track_id, started_at),
        )
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return jsonify(ok=True)


@app.post("/admin/finish")
def admin_finish():
    if not session.get("admin"):
        return "", 403
    db = get_db()
    db.execute("UPDATE game_state SET status = 'finished' WHERE id = 1")
    return jsonify(ok=True)


@app.post("/admin/settings")
def admin_settings():
    if not session.get("admin"):
        return jsonify(error="Unauthorized"), 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error="Settings must be a JSON object"), 400
    settings = {}
    for key in ("hints_enabled", "submissions_enabled"):
        if key in data:
            if type(data[key]) is not bool:
                return jsonify(error=f"{key} must be a boolean"), 400
            settings[key] = int(data[key])
    if not settings:
        return jsonify(error="No settings provided"), 400

    db = get_db()
    assignments = ", ".join(f"{key} = ?" for key in settings)
    db.execute(
        f"UPDATE game_state SET {assignments} WHERE id = 1",
        tuple(settings.values()),
    )
    return jsonify(ok=True)


@app.post("/admin/kick")
def admin_kick():
    if not session.get("admin"):
        return "", 403
    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify(error="Missing player_id"), 400
    db = get_db()
    db.execute("DELETE FROM submissions WHERE player_id = ?", (player_id,))
    db.execute("DELETE FROM player_questions WHERE player_id = ?", (player_id,))
    db.execute("DELETE FROM players WHERE id = ?", (player_id,))
    return jsonify(ok=True)


@app.post("/admin/reset")
def admin_reset():
    if not session.get("admin"):
        return "", 403
    db = get_db()
    db.execute("DELETE FROM submissions")
    db.execute("DELETE FROM player_questions")
    db.execute("DELETE FROM players")
    db.execute(
        """UPDATE game_state
           SET status = 'lobby', started_at = NULL, hints_enabled = 1, submissions_enabled = 1
           WHERE id = 1"""
    )
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)

