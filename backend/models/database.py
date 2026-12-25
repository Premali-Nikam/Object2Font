"""SQLite persistence layer for Object2Font."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "object2font.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:12]
    return f"{prefix}_{token}" if prefix else token


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                material_label TEXT DEFAULT '',
                output_mode TEXT DEFAULT 'both',
                generation_mode TEXT DEFAULT 'local',
                style_json TEXT DEFAULT '{}',
                settings_json TEXT DEFAULT '{}',
                font_version INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reference_letters (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                char_label TEXT NOT NULL,
                original_path TEXT NOT NULL,
                processed_path TEXT NOT NULL,
                remove_bg INTEGER DEFAULT 1,
                bg_tolerance INTEGER DEFAULT 38,
                is_primary INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS glyphs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                char TEXT NOT NULL,
                category TEXT NOT NULL,
                image_path TEXT DEFAULT '',
                mask_path TEXT DEFAULT '',
                svg_path TEXT DEFAULT '',
                status TEXT DEFAULT 'pending',
                approved INTEGER DEFAULT 1,
                source TEXT DEFAULT 'local',
                transform_json TEXT DEFAULT '{}',
                updated_at TEXT NOT NULL,
                UNIQUE(project_id, char),
                FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )


def _decode_project(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"] or "",
        "material_label": row["material_label"] or "",
        "output_mode": row["output_mode"] or "both",
        "generation_mode": row["generation_mode"] or "local",
        "style": json.loads(row["style_json"] or "{}"),
        "settings": json.loads(row["settings_json"] or "{}"),
        "font_version": row["font_version"] or 0,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _decode_reference(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "char_label": row["char_label"],
        "original_path": row["original_path"],
        "processed_path": row["processed_path"],
        "remove_bg": bool(row["remove_bg"]),
        "bg_tolerance": int(row["bg_tolerance"]),
        "is_primary": bool(row["is_primary"]),
        "created_at": row["created_at"],
    }


def _decode_glyph(row: sqlite3.Row) -> dict[str, Any]:
    default_transform = {
        "scale": 1.0,
        "offset_x": 0.0,
        "offset_y": 0.0,
        "rotation": 0.0,
        "threshold": 128,
        "contrast": 1.0,
        "brightness": 1.0,
        "invert": False,
        "smoothing": 2.0,
        "padding": 0.08,
    }
    raw = json.loads(row["transform_json"] or "{}")
    merged = {**default_transform, **raw}
    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "char": row["char"],
        "category": row["category"],
        "image_path": row["image_path"] or "",
        "mask_path": row["mask_path"] or "",
        "svg_path": row["svg_path"] or "",
        "status": row["status"],
        "approved": bool(row["approved"]),
        "source": row["source"] or "local",
        "transform": merged,
        "updated_at": row["updated_at"],
    }


# ─── Projects ─────────────────────────────────────────────────────────────────

def create_project(
    name: str,
    description: str = "",
    output_mode: str = "both",
    generation_mode: str = "local",
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    pid = new_id("prj")
    now = utc_now()
    default_settings = {
        "font_family": name.strip() or "Object2Font Custom",
        "letter_spacing": 0,
        "word_spacing": 240,
        "line_height": 1.2,
        "organic_roughness": 0.45,
        "texture_scale": 1.0,
        "bevel_strength": 0.65,
        "shadow_strength": 0.45,
        "transfer_mode": "auto",
        "vector_threshold": 128,
        "vector_smoothing": 2.0,
        "preserve_color": True,
    }
    if settings:
        default_settings.update(settings)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO projects (
                id, name, description, output_mode, generation_mode,
                style_json, settings_json, font_version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pid,
                name.strip() or "Untitled Typeface",
                description.strip(),
                output_mode,
                generation_mode,
                "{}",
                json.dumps(default_settings),
                0,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (pid,)).fetchone()
    return _decode_project(row)


def list_projects() -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM projects ORDER BY updated_at DESC"
        ).fetchall()
        projects = []
        for row in rows:
            p = _decode_project(row)
            counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready,
                    SUM(CASE WHEN status = 'ready' AND approved = 1 THEN 1 ELSE 0 END) AS approved
                FROM glyphs WHERE project_id = ?
                """,
                (p["id"],),
            ).fetchone()
            refs = conn.execute(
                "SELECT id, char_label, is_primary FROM reference_letters WHERE project_id = ? ORDER BY is_primary DESC, created_at ASC",
                (p["id"],),
            ).fetchall()
            p["glyph_counts"] = {
                "total": int(counts["total"] or 0),
                "ready": int(counts["ready"] or 0),
                "approved": int(counts["approved"] or 0),
            }
            p["references_count"] = len(refs)
            p["primary_ref_id"] = refs[0]["id"] if refs else None
            projects.append(p)
        return projects


def get_project(project_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not row:
            return None
        project = _decode_project(row)
        refs = conn.execute(
            "SELECT * FROM reference_letters WHERE project_id = ? ORDER BY is_primary DESC, created_at ASC",
            (project_id,),
        ).fetchall()
        glyphs = conn.execute(
            "SELECT * FROM glyphs WHERE project_id = ? ORDER BY char ASC",
            (project_id,),
        ).fetchall()
        project["references"] = [_decode_reference(r) for r in refs]
        project["glyphs"] = [_decode_glyph(g) for g in glyphs]
        return project


def update_project(project_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"name", "description", "material_label", "output_mode", "generation_mode", "font_version"}
    sets: list[str] = []
    values: list[Any] = []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = ?")
            values.append(v)
        elif k == "style":
            sets.append("style_json = ?")
            values.append(json.dumps(v))
        elif k == "settings":
            sets.append("settings_json = ?")
            values.append(json.dumps(v))
    if not sets:
        return get_project(project_id)
    sets.append("updated_at = ?")
    values.append(utc_now())
    values.append(project_id)
    with get_conn() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id = ?", values)
    return get_project(project_id)


def bump_font_version(project_id: str) -> int:
    with get_conn() as conn:
        conn.execute(
            "UPDATE projects SET font_version = font_version + 1, updated_at = ? WHERE id = ?",
            (utc_now(), project_id),
        )
        row = conn.execute("SELECT font_version FROM projects WHERE id = ?", (project_id,)).fetchone()
        return int(row["font_version"]) if row else 0


def delete_project(project_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cur.rowcount > 0


# ─── Reference Letters ────────────────────────────────────────────────────────

def add_reference(
    project_id: str,
    char_label: str,
    original_path: str,
    processed_path: str,
    remove_bg: bool = True,
    bg_tolerance: int = 38,
    is_primary: bool = False,
) -> dict[str, Any]:
    rid = new_id("ref")
    now = utc_now()
    with get_conn() as conn:
        existing_count = conn.execute(
            "SELECT COUNT(*) AS c FROM reference_letters WHERE project_id = ?",
            (project_id,),
        ).fetchone()["c"]
        if existing_count == 0:
            is_primary = True
        elif is_primary:
            conn.execute(
                "UPDATE reference_letters SET is_primary = 0 WHERE project_id = ?",
                (project_id,),
            )
        conn.execute(
            """
            INSERT INTO reference_letters (
                id, project_id, char_label, original_path, processed_path,
                remove_bg, bg_tolerance, is_primary, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rid,
                project_id,
                char_label[:4] if char_label else "A",
                original_path,
                processed_path,
                int(remove_bg),
                int(bg_tolerance),
                int(is_primary),
                now,
            ),
        )
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
        row = conn.execute("SELECT * FROM reference_letters WHERE id = ?", (rid,)).fetchone()
    return _decode_reference(row)


def get_reference(ref_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM reference_letters WHERE id = ?", (ref_id,)).fetchone()
        return _decode_reference(row) if row else None


def get_project_references(project_id: str) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM reference_letters WHERE project_id = ? ORDER BY is_primary DESC, created_at ASC",
            (project_id,),
        ).fetchall()
        return [_decode_reference(r) for r in rows]


def update_reference(ref_id: str, **fields: Any) -> dict[str, Any] | None:
    allowed = {"char_label", "processed_path", "remove_bg", "bg_tolerance", "is_primary"}
    sets: list[str] = []
    values: list[Any] = []
    with get_conn() as conn:
        ref = conn.execute("SELECT * FROM reference_letters WHERE id = ?", (ref_id,)).fetchone()
        if not ref:
            return None
        if fields.get("is_primary"):
            conn.execute(
                "UPDATE reference_letters SET is_primary = 0 WHERE project_id = ?",
                (ref["project_id"],),
            )
        for k, v in fields.items():
            if k in allowed:
                sets.append(f"{k} = ?")
                values.append(int(v) if isinstance(v, bool) else v)
        if sets:
            values.append(ref_id)
            conn.execute(f"UPDATE reference_letters SET {', '.join(sets)} WHERE id = ?", values)
            conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (utc_now(), ref["project_id"]))
        row = conn.execute("SELECT * FROM reference_letters WHERE id = ?", (ref_id,)).fetchone()
        return _decode_reference(row)


def delete_reference(ref_id: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM reference_letters WHERE id = ?", (ref_id,)).fetchone()
        if not row:
            return None
        decoded = _decode_reference(row)
        conn.execute("DELETE FROM reference_letters WHERE id = ?", (ref_id,))
        if decoded["is_primary"]:
            nxt = conn.execute(
                "SELECT id FROM reference_letters WHERE project_id = ? ORDER BY created_at ASC LIMIT 1",
                (decoded["project_id"],),
            ).fetchone()
            if nxt:
                conn.execute("UPDATE reference_letters SET is_primary = 1 WHERE id = ?", (nxt["id"],))
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (utc_now(), decoded["project_id"]))
        return decoded


# ─── Glyphs ───────────────────────────────────────────────────────────────────

def upsert_glyph(
    project_id: str,
    char: str,
    category: str,
    image_path: str = "",
    mask_path: str = "",
    svg_path: str = "",
    status: str = "ready",
    approved: bool = True,
    source: str = "local",
    transform: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = utc_now()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM glyphs WHERE project_id = ? AND char = ?",
            (project_id, char),
        ).fetchone()
        if existing:
            merged_tf = json.loads(existing["transform_json"] or "{}")
            if transform:
                merged_tf.update(transform)
            conn.execute(
                """
                UPDATE glyphs
                SET category = ?, image_path = ?, mask_path = ?, svg_path = ?,
                    status = ?, approved = ?, source = ?, transform_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    category,
                    image_path or existing["image_path"],
                    mask_path or existing["mask_path"],
                    svg_path or existing["svg_path"],
                    status,
                    int(approved),
                    source,
                    json.dumps(merged_tf),
                    now,
                    existing["id"],
                ),
            )
            row = conn.execute("SELECT * FROM glyphs WHERE id = ?", (existing["id"],)).fetchone()
        else:
            gid = new_id("gly")
            conn.execute(
                """
                INSERT INTO glyphs (
                    id, project_id, char, category, image_path, mask_path, svg_path,
                    status, approved, source, transform_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    gid,
                    project_id,
                    char,
                    category,
                    image_path,
                    mask_path,
                    svg_path,
                    status,
                    int(approved),
                    source,
                    json.dumps(transform or {}),
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM glyphs WHERE id = ?", (gid,)).fetchone()
        conn.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))
    return _decode_glyph(row)


def get_glyph(project_id: str, char: str) -> dict[str, Any] | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM glyphs WHERE project_id = ? AND char = ?",
            (project_id, char),
        ).fetchone()
        return _decode_glyph(row) if row else None


def get_project_glyphs(project_id: str, approved_only: bool = False) -> list[dict[str, Any]]:
    with get_conn() as conn:
        if approved_only:
            rows = conn.execute(
                "SELECT * FROM glyphs WHERE project_id = ? AND status = 'ready' AND approved = 1 ORDER BY char ASC",
                (project_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM glyphs WHERE project_id = ? ORDER BY char ASC",
                (project_id,),
            ).fetchall()
        return [_decode_glyph(r) for r in rows]


# ─── App Settings ─────────────────────────────────────────────────────────────

def get_setting(key: str, default: str = "") -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (key, value, utc_now()),
        )
