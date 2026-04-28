import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "admin_portal.db"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS admins (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opportunities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                duration TEXT NOT NULL,
                start_date TEXT NOT NULL,
                description TEXT NOT NULL,
                skills_to_gain TEXT NOT NULL,
                category TEXT NOT NULL,
                future_opportunities TEXT NOT NULL,
                max_applicants INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_id INTEGER NOT NULL,
                token TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY(admin_id) REFERENCES admins(id) ON DELETE CASCADE
            );
            """
        )


app = Flask(__name__, static_folder="sky", static_url_path="")
app.config["SECRET_KEY"] = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me")
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)


@app.after_request
def add_no_cache_headers(response):
    response.headers["Cache-Control"] = "no-store"
    return response


def require_json():
    if not request.is_json:
        return jsonify({"error": "Invalid request format"}), 400
    return None


def get_current_admin_id():
    return session.get("admin_id")


def get_current_admin_name():
    return session.get("admin_name")


def serialize_opportunity(row: sqlite3.Row):
    skills = [item.strip() for item in row["skills_to_gain"].split(",") if item.strip()]
    return {
        "id": row["id"],
        "name": row["name"],
        "duration": row["duration"],
        "startDate": row["start_date"],
        "description": row["description"],
        "skills": skills,
        "category": row["category"],
        "futureOpportunities": row["future_opportunities"],
        "maxApplicants": row["max_applicants"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def validate_opportunity_payload(payload):
    required_fields = [
        "name",
        "duration",
        "startDate",
        "description",
        "skills",
        "category",
        "futureOpportunities",
    ]
    for field in required_fields:
        if field not in payload:
            return f"{field} is required"

    if not str(payload.get("name", "")).strip():
        return "Opportunity Name is required"
    if not str(payload.get("duration", "")).strip():
        return "Duration is required"
    if not str(payload.get("startDate", "")).strip():
        return "Start Date is required"
    if not str(payload.get("description", "")).strip():
        return "Description is required"
    if not str(payload.get("futureOpportunities", "")).strip():
        return "Future Opportunities is required"

    category = str(payload.get("category", "")).strip()
    allowed_categories = {"Technology", "Business", "Design", "Marketing", "Data Science", "Other"}
    if category not in allowed_categories:
        return "Category is invalid"

    raw_skills = payload.get("skills")
    if isinstance(raw_skills, list):
        skills = [str(item).strip() for item in raw_skills if str(item).strip()]
    else:
        skills = [item.strip() for item in str(raw_skills).split(",") if item.strip()]
    if not skills:
        return "Skills to Gain is required"

    max_applicants = payload.get("maxApplicants")
    if max_applicants in ("", None):
        parsed_max = None
    else:
        try:
            parsed_max = int(max_applicants)
            if parsed_max < 0:
                return "Maximum Applicants cannot be negative"
        except (ValueError, TypeError):
            return "Maximum Applicants must be a number"

    return {
        "name": str(payload["name"]).strip(),
        "duration": str(payload["duration"]).strip(),
        "start_date": str(payload["startDate"]).strip(),
        "description": str(payload["description"]).strip(),
        "skills_to_gain": ", ".join(skills),
        "category": category,
        "future_opportunities": str(payload["futureOpportunities"]).strip(),
        "max_applicants": parsed_max,
    }


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "admin.html")


@app.route("/api/auth/signup", methods=["POST"])
def signup():
    invalid = require_json()
    if invalid:
        return invalid

    payload = request.get_json(silent=True) or {}
    full_name = str(payload.get("fullName", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    confirm_password = str(payload.get("confirmPassword", ""))

    if not all([full_name, email, password, confirm_password]):
        return jsonify({"error": "All fields are required"}), 400
    if "@" not in email or "." not in email.split("@")[-1]:
        return jsonify({"error": "Please enter a valid email address"}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if password != confirm_password:
        return jsonify({"error": "Passwords do not match"}), 400

    now = to_iso(utcnow())
    with get_db() as conn:
        existing = conn.execute("SELECT id FROM admins WHERE email = ?", (email,)).fetchone()
        if existing:
            return jsonify({"error": "Account already exists"}), 409
        conn.execute(
            "INSERT INTO admins(full_name, email, password_hash, created_at) VALUES (?, ?, ?, ?)",
            (full_name, email, generate_password_hash(password), now),
        )

    return jsonify({"message": "Account created successfully"}), 201


@app.route("/api/auth/login", methods=["POST"])
def login():
    invalid = require_json()
    if invalid:
        return invalid

    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    remember_me = bool(payload.get("rememberMe", False))

    with get_db() as conn:
        admin = conn.execute("SELECT * FROM admins WHERE email = ?", (email,)).fetchone()

    if not admin or not check_password_hash(admin["password_hash"], password):
        return jsonify({"error": "Invalid email or password"}), 401

    session.clear()
    session["admin_id"] = admin["id"]
    session["admin_name"] = admin["full_name"]
    session["admin_email"] = admin["email"]
    session.permanent = remember_me

    return jsonify(
        {
            "message": "Login successful",
            "admin": {
                "id": admin["id"],
                "fullName": admin["full_name"],
                "email": admin["email"],
            },
        }
    )


@app.route("/api/auth/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "Logged out"})


@app.route("/api/auth/session", methods=["GET"])
def session_status():
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"authenticated": False})
    return jsonify(
        {
            "authenticated": True,
            "admin": {
                "id": admin_id,
                "fullName": get_current_admin_name(),
                "email": session.get("admin_email"),
            },
        }
    )


@app.route("/api/auth/forgot-password", methods=["POST"])
def forgot_password():
    invalid = require_json()
    if invalid:
        return invalid

    payload = request.get_json(silent=True) or {}
    email = str(payload.get("email", "")).strip().lower()
    generic_message = "If the email exists, a reset link has been generated."

    if not email:
        return jsonify({"message": generic_message})

    with get_db() as conn:
        admin = conn.execute("SELECT id FROM admins WHERE email = ?", (email,)).fetchone()
        if admin:
            token = secrets.token_urlsafe(32)
            expires_at = to_iso(utcnow() + timedelta(hours=1))
            created_at = to_iso(utcnow())
            conn.execute(
                """
                INSERT INTO password_reset_tokens(admin_id, token, expires_at, used, created_at)
                VALUES (?, ?, ?, 0, ?)
                """,
                (admin["id"], token, expires_at, created_at),
            )
            reset_link = f"{request.host_url.rstrip('/')}/reset-password/{token}"
            app.logger.info("Generated password reset link for %s: %s", email, reset_link)

    return jsonify({"message": generic_message})


@app.route("/api/auth/reset-password/<token>", methods=["POST"])
def reset_password(token: str):
    invalid = require_json()
    if invalid:
        return invalid

    payload = request.get_json(silent=True) or {}
    password = str(payload.get("password", ""))
    confirm_password = str(payload.get("confirmPassword", ""))

    if not password or len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters"}), 400
    if password != confirm_password:
        return jsonify({"error": "Passwords do not match"}), 400

    with get_db() as conn:
        token_row = conn.execute(
            "SELECT * FROM password_reset_tokens WHERE token = ?",
            (token,),
        ).fetchone()

        if not token_row:
            return jsonify({"error": "Invalid reset link"}), 400
        if token_row["used"] == 1:
            return jsonify({"error": "Reset link has already been used"}), 400
        if parse_iso(token_row["expires_at"]) < utcnow():
            return jsonify({"error": "Reset link has expired"}), 400

        conn.execute(
            "UPDATE admins SET password_hash = ? WHERE id = ?",
            (generate_password_hash(password), token_row["admin_id"]),
        )
        conn.execute(
            "UPDATE password_reset_tokens SET used = 1 WHERE id = ?",
            (token_row["id"],),
        )

    return jsonify({"message": "Password reset successful"})


@app.route("/api/opportunities", methods=["GET"])
def list_opportunities():
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM opportunities WHERE admin_id = ? ORDER BY created_at DESC",
            (admin_id,),
        ).fetchall()

    return jsonify({"opportunities": [serialize_opportunity(row) for row in rows]})


@app.route("/api/opportunities", methods=["POST"])
def create_opportunity():
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"error": "Unauthorized"}), 401

    invalid = require_json()
    if invalid:
        return invalid

    parsed = validate_opportunity_payload(request.get_json(silent=True) or {})
    if isinstance(parsed, str):
        return jsonify({"error": parsed}), 400

    now = to_iso(utcnow())
    with get_db() as conn:
        cursor = conn.execute(
            """
            INSERT INTO opportunities (
                admin_id, name, duration, start_date, description,
                skills_to_gain, category, future_opportunities,
                max_applicants, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                admin_id,
                parsed["name"],
                parsed["duration"],
                parsed["start_date"],
                parsed["description"],
                parsed["skills_to_gain"],
                parsed["category"],
                parsed["future_opportunities"],
                parsed["max_applicants"],
                now,
                now,
            ),
        )
        opportunity_id = cursor.lastrowid
        row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,)).fetchone()

    return jsonify({"opportunity": serialize_opportunity(row)}), 201


@app.route("/api/opportunities/<int:opportunity_id>", methods=["GET"])
def get_opportunity(opportunity_id: int):
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM opportunities WHERE id = ? AND admin_id = ?",
            (opportunity_id, admin_id),
        ).fetchone()

    if not row:
        return jsonify({"error": "Opportunity not found"}), 404
    return jsonify({"opportunity": serialize_opportunity(row)})


@app.route("/api/opportunities/<int:opportunity_id>", methods=["PUT"])
def update_opportunity(opportunity_id: int):
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"error": "Unauthorized"}), 401

    invalid = require_json()
    if invalid:
        return invalid

    parsed = validate_opportunity_payload(request.get_json(silent=True) or {})
    if isinstance(parsed, str):
        return jsonify({"error": parsed}), 400

    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM opportunities WHERE id = ? AND admin_id = ?",
            (opportunity_id, admin_id),
        ).fetchone()
        if not existing:
            return jsonify({"error": "Opportunity not found"}), 404

        conn.execute(
            """
            UPDATE opportunities
            SET name = ?, duration = ?, start_date = ?, description = ?,
                skills_to_gain = ?, category = ?, future_opportunities = ?,
                max_applicants = ?, updated_at = ?
            WHERE id = ? AND admin_id = ?
            """,
            (
                parsed["name"],
                parsed["duration"],
                parsed["start_date"],
                parsed["description"],
                parsed["skills_to_gain"],
                parsed["category"],
                parsed["future_opportunities"],
                parsed["max_applicants"],
                to_iso(utcnow()),
                opportunity_id,
                admin_id,
            ),
        )
        row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,)).fetchone()

    return jsonify({"opportunity": serialize_opportunity(row)})


@app.route("/api/opportunities/<int:opportunity_id>", methods=["DELETE"])
def delete_opportunity(opportunity_id: int):
    admin_id = get_current_admin_id()
    if not admin_id:
        return jsonify({"error": "Unauthorized"}), 401

    with get_db() as conn:
        existing = conn.execute(
            "SELECT id FROM opportunities WHERE id = ? AND admin_id = ?",
            (opportunity_id, admin_id),
        ).fetchone()
        if not existing:
            return jsonify({"error": "Opportunity not found"}), 404
        conn.execute(
            "DELETE FROM opportunities WHERE id = ? AND admin_id = ?",
            (opportunity_id, admin_id),
        )

    return jsonify({"message": "Opportunity deleted"})


@app.route("/reset-password/<token>", methods=["GET"])
def reset_password_info(token: str):
    with get_db() as conn:
        row = conn.execute(
            "SELECT expires_at, used FROM password_reset_tokens WHERE token = ?",
            (token,),
        ).fetchone()

    if not row:
        return "Invalid reset link", 400
    if row["used"] == 1:
        return "Reset link has already been used", 400
    if parse_iso(row["expires_at"]) < utcnow():
        return "Reset link has expired", 400
    return "Reset link is valid. Use POST /api/auth/reset-password/<token> to reset the password.", 200


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
