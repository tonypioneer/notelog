import base64
import os
import socket
import sqlite3
import subprocess
import uuid
from datetime import datetime

from flask import Flask, g, jsonify, render_template, request, send_from_directory


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "notelog.db")
PHOTOS_DIR = os.path.join(BASE_DIR, "photos")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200 MB

os.makedirs(PHOTOS_DIR, exist_ok=True)

# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS notes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            text        TEXT    NOT NULL DEFAULT '',
            date        TEXT    NOT NULL DEFAULT '',
            time        TEXT    NOT NULL DEFAULT '',
            latitude    TEXT    NOT NULL DEFAULT '',
            longitude   TEXT    NOT NULL DEFAULT '',
            address     TEXT    NOT NULL DEFAULT '',
            weather     TEXT    NOT NULL DEFAULT '',
            temperature TEXT    NOT NULL DEFAULT '',
            photo_count INTEGER NOT NULL DEFAULT 0,
            created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS photos (
            id       INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id  INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            filename TEXT    NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_photos_note ON photos(note_id);
    """)
    db.close()


# ---------------------------------------------------------------------------
# API: receive POST from iPhone Shortcut
# ---------------------------------------------------------------------------

@app.post("/api/log")
def api_log():
    data = request.get_json(silent=True) or {}

    text = str(data.get("text", "")).strip()
    date = str(data.get("date", ""))
    time_str = str(data.get("time", ""))
    lat = str(data.get("latitude", ""))
    lon = str(data.get("longitude", ""))
    address = str(data.get("address", ""))
    weather = str(data.get("weatherCondition", ""))
    temperature = str(data.get("temperature", ""))
    photo_count_raw = data.get("photoCount", "0")
    photos_b64_joined = str(data.get("photosBase64Joined", ""))

    db = get_db()
    cur = db.execute(
        """INSERT INTO notes
           (text, date, time, latitude, longitude, address, weather, temperature, photo_count)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (text, date, time_str, lat, lon, address, weather, temperature, int(photo_count_raw or 0)),
    )
    note_id = cur.lastrowid

    saved_photos = []
    if photos_b64_joined:
        chunks = [c for c in photos_b64_joined.split("|||") if c.strip()]
        for chunk in chunks:
            try:
                img_bytes = base64.b64decode(chunk)
            except Exception:
                continue

            uid = uuid.uuid4().hex[:8]
            fname = f"{note_id}_{uid}.jpg"
            fpath = os.path.join(PHOTOS_DIR, fname)

            # iPhone 照片可能是 HEIC/TIFF 等浏览器不支持的格式，统一用 sips 转为 JPEG
            tmp_raw = os.path.join(PHOTOS_DIR, f"{note_id}_{uid}_tmp.dat")
            with open(tmp_raw, "wb") as f:
                f.write(img_bytes)
            try:
                subprocess.run(
                    ["sips", "-s", "format", "jpeg", tmp_raw, "--out", fpath],
                    check=True, capture_output=True, timeout=30,
                )
            except Exception:
                os.rename(tmp_raw, fpath)
            finally:
                if os.path.exists(tmp_raw):
                    os.remove(tmp_raw)

            db.execute("INSERT INTO photos (note_id, filename) VALUES (?, ?)", (note_id, fname))
            saved_photos.append(fname)

    actual_count = len(saved_photos)
    if actual_count != int(photo_count_raw or 0):
        db.execute("UPDATE notes SET photo_count = ? WHERE id = ?", (actual_count, note_id))

    db.commit()

    preview = (text[:30] + "…") if len(text) > 30 else text

    info_items = []
    info_items.append(f"<li>📅 {date} {time_str}</li>")
    if address:
        info_items.append(f"<li>📍 {address}</li>")
    if weather and temperature:
        info_items.append(f"<li>🌤 {weather}，{temperature}</li>")
    if actual_count > 0:
        info_items.append(f"<li>🖼 {actual_count} 张照片已上传</li>")

    html = f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
body{{font-family:-apple-system,sans-serif;background:#f5f5f7;padding:24px 24px 0;color:#1d1d1f}}
.card{{background:#fff;border-radius:16px;padding:24px;max-width:480px;
  box-shadow:0 2px 12px rgba(0,0,0,.08)}}
.badge{{display:inline-block;background:#34c759;color:#fff;font-size:13px;font-weight:600;
  padding:4px 12px;border-radius:20px;margin-bottom:16px}}
.title{{font-size:18px;font-weight:600;line-height:1.5;margin-bottom:16px}}
ul{{list-style:none;display:flex;flex-direction:column;gap:8px}}
li{{font-size:14px;color:#6e6e73;line-height:1.5}}
</style></head><body>
<div class="card">
  <span class="badge">✓ 已保存</span>
  <div class="title">「{preview}」</div>
  <ul>{"".join(info_items)}</ul>
</div>
</body></html>"""

    return html, 201, {"Content-Type": "text/html; charset=utf-8"}


# ---------------------------------------------------------------------------
# Web: notes list
# ---------------------------------------------------------------------------

@app.get("/")
def index():
    db = get_db()
    notes = db.execute(
        "SELECT * FROM notes ORDER BY id DESC"
    ).fetchall()
    local_ip = get_local_ip()
    return render_template("index.html", notes=notes, local_ip=local_ip)


# ---------------------------------------------------------------------------
# Web: note detail
# ---------------------------------------------------------------------------

@app.get("/note/<int:note_id>")
def detail(note_id):
    db = get_db()
    note = db.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    if note is None:
        return "Note not found", 404
    photos = db.execute(
        "SELECT filename FROM photos WHERE note_id = ? ORDER BY id", (note_id,)
    ).fetchall()
    return render_template("detail.html", note=note, photos=photos)


# ---------------------------------------------------------------------------
# Serve photo files
# ---------------------------------------------------------------------------

@app.get("/photos/<path:filename>")
def serve_photo(filename):
    return send_from_directory(PHOTOS_DIR, filename)


# ---------------------------------------------------------------------------
# API: delete note
# ---------------------------------------------------------------------------

@app.delete("/api/note/<int:note_id>")
def api_delete_note(note_id):
    db = get_db()
    photos = db.execute("SELECT filename FROM photos WHERE note_id = ?", (note_id,)).fetchall()
    for p in photos:
        fpath = os.path.join(PHOTOS_DIR, p["filename"])
        if os.path.exists(fpath):
            os.remove(fpath)
    db.execute("DELETE FROM photos WHERE note_id = ?", (note_id,))
    db.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    db.commit()
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# Boot
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db()
    print(f"\n  NoteLog Server")
    print(f"  Database : {DB_PATH}")
    print(f"  Photos   : {PHOTOS_DIR}")
    print(f"  Web UI   : http://0.0.0.0:8580")
    print(f"  POST API : http://0.0.0.0:8580/api/log\n")
    app.run(host="0.0.0.0", port=8580, debug=True)
