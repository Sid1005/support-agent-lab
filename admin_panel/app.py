import sqlite3
import os
import string
import random
from datetime import datetime

from flask import Flask, render_template, request, redirect, url_for, flash, g

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-secret-key-change-in-prod")

# Use /tmp on Vercel (writable), local path otherwise
DB_PATH = "/tmp/admin.db" if os.environ.get("VERCEL") else os.path.join(os.path.dirname(__file__), "admin.db")

AVAILABLE_LICENSES = ["Office 365", "Slack Pro", "GitHub Enterprise", "Jira", "Zoom Business"]
ROLES = ["Admin", "Engineer", "Member", "Viewer"]


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'Member',
            status TEXT NOT NULL DEFAULT 'active',
            password_hash TEXT NOT NULL DEFAULT 'hashed_default_123',
            created_at TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS licenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            product TEXT NOT NULL,
            assigned_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)
    db.commit()

    count = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if count == 0:
        seed_users = [
            ("john@company.com", "John Doe", "Admin", "active"),
            ("jane.smith@company.com", "Jane Smith", "Member", "active"),
            ("bob.wilson@company.com", "Bob Wilson", "Engineer", "active"),
            ("alice.jones@company.com", "Alice Jones", "Viewer", "active"),
            ("mike.brown@company.com", "Mike Brown", "Member", "locked"),
            ("sarah.lee@company.com", "Sarah Lee", "Admin", "active"),
            ("tom.davis@company.com", "Tom Davis", "Viewer", "disabled"),
            ("emily.chen@company.com", "Emily Chen", "Member", "active"),
        ]
        now = datetime.now().isoformat()
        for email, name, role, status in seed_users:
            db.execute(
                "INSERT INTO users (email, name, role, status, created_at) VALUES (?, ?, ?, ?, ?)",
                (email, name, role, status, now),
            )

        # Slack Pro audit demo: several active users keep Slack; locked (mike) and disabled (tom) should lose it.
        seed_licenses = [
            (1, "Office 365"),
            (1, "GitHub Enterprise"),
            (1, "Slack Pro"),
            (2, "Slack Pro"),
            (3, "Jira"),
            (4, "Slack Pro"),
            (5, "Slack Pro"),
            (6, "Office 365"),
            (6, "Zoom Business"),
            (6, "Slack Pro"),
            (7, "Slack Pro"),
            (8, "Slack Pro"),
        ]
        for user_id, product in seed_licenses:
            db.execute(
                "INSERT INTO licenses (user_id, product, assigned_at) VALUES (?, ?, ?)",
                (user_id, product, now),
            )

    db.commit()
    db.close()


def generate_password(length=12):
    chars = string.ascii_letters + string.digits + "!@#$%"
    return "".join(random.choice(chars) for _ in range(length))


def mock_plain_password_from_hash(password_hash: str) -> str:
    """Demo only: passwords are stored as 'hashed_' + plaintext."""
    if not password_hash:
        return "—"
    prefix = "hashed_"
    if password_hash.startswith(prefix):
        return password_hash[len(prefix):]
    return password_hash


@app.route("/")
def dashboard():
    db = get_db()
    total = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    active = db.execute("SELECT COUNT(*) FROM users WHERE status = 'active'").fetchone()[0]
    locked = db.execute("SELECT COUNT(*) FROM users WHERE status = 'locked'").fetchone()[0]
    disabled = db.execute("SELECT COUNT(*) FROM users WHERE status = 'disabled'").fetchone()[0]
    license_count = db.execute("SELECT COUNT(*) FROM licenses").fetchone()[0]
    slack_pro_count = db.execute(
        "SELECT COUNT(*) FROM licenses WHERE product = ?", ("Slack Pro",)
    ).fetchone()[0]
    license_breakdown = db.execute(
        "SELECT product, COUNT(*) as cnt FROM licenses GROUP BY product ORDER BY cnt DESC"
    ).fetchall()
    return render_template(
        "dashboard.html",
        total=total, active=active, locked=locked,
        disabled=disabled, license_count=license_count,
        slack_pro_count=slack_pro_count,
        license_breakdown=license_breakdown,
    )


@app.route("/users")
def users_list():
    db = get_db()
    search = request.args.get("search", "").strip()
    if search:
        users = db.execute(
            "SELECT * FROM users WHERE email LIKE ? OR name LIKE ? ORDER BY name",
            (f"%{search}%", f"%{search}%"),
        ).fetchall()
    else:
        users = db.execute("SELECT * FROM users ORDER BY name").fetchall()

    rows = db.execute(
        "SELECT user_id, product, assigned_at FROM licenses ORDER BY user_id, product"
    ).fetchall()
    licenses_by_user: dict[int, list[dict]] = {}
    for row in rows:
        uid = row["user_id"]
        licenses_by_user.setdefault(uid, []).append(
            {"product": row["product"], "assigned_at": row["assigned_at"]}
        )

    return render_template(
        "users.html", users=users, search=search, licenses_by_user=licenses_by_user
    )


@app.route("/users/<int:user_id>")
def user_detail(user_id):
    db = get_db()
    user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("users_list"))
    licenses = db.execute("SELECT * FROM licenses WHERE user_id = ?", (user_id,)).fetchall()
    assigned_products = [lic["product"] for lic in licenses]
    available = [p for p in AVAILABLE_LICENSES if p not in assigned_products]
    current_password_plain = mock_plain_password_from_hash(user["password_hash"])
    return render_template(
        "user_detail.html",
        user=user, licenses=licenses,
        available_licenses=available, roles=ROLES,
        current_password_plain=current_password_plain,
    )


MIN_PASSWORD_LENGTH = 8


@app.route("/users/<int:user_id>/reset-password", methods=["POST"])
def reset_password(user_id):
    db = get_db()
    user = db.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user:
        flash("User not found.", "error")
        return redirect(url_for("users_list"))

    new_password = (request.form.get("new_password") or "").strip()
    confirm = (request.form.get("confirm_password") or "").strip()

    if not new_password:
        flash("Password is required.", "error")
        return redirect(url_for("user_detail", user_id=user_id))
    if len(new_password) < MIN_PASSWORD_LENGTH:
        flash(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.", "error")
        return redirect(url_for("user_detail", user_id=user_id))
    if new_password != confirm:
        flash("Passwords do not match.", "error")
        return redirect(url_for("user_detail", user_id=user_id))

    db.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (f"hashed_{new_password}", user_id),
    )
    db.commit()
    flash("Password updated successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/toggle-lock", methods=["POST"])
def toggle_lock(user_id):
    db = get_db()
    user = db.execute("SELECT status FROM users WHERE id = ?", (user_id,)).fetchone()
    new_status = "locked" if user["status"] == "active" else "active"
    db.execute("UPDATE users SET status = ? WHERE id = ?", (new_status, user_id))
    db.commit()
    action = "locked" if new_status == "locked" else "unlocked"
    flash(f"Account {action} successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/update-role", methods=["POST"])
def update_role(user_id):
    db = get_db()
    new_role = request.form.get("role")
    if new_role in ROLES:
        db.execute("UPDATE users SET role = ? WHERE id = ?", (new_role, user_id))
        db.commit()
        flash(f"Role updated to {new_role}.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/assign-license", methods=["POST"])
def assign_license(user_id):
    db = get_db()
    product = request.form.get("product")
    if product in AVAILABLE_LICENSES:
        existing = db.execute(
            "SELECT id FROM licenses WHERE user_id = ? AND product = ?", (user_id, product)
        ).fetchone()
        if not existing:
            db.execute(
                "INSERT INTO licenses (user_id, product, assigned_at) VALUES (?, ?, ?)",
                (user_id, product, datetime.now().isoformat()),
            )
            db.commit()
            flash(f"License '{product}' assigned successfully.", "success")
        else:
            flash(f"User already has '{product}' license.", "warning")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/<int:user_id>/remove-license/<int:license_id>", methods=["POST"])
def remove_license(user_id, license_id):
    db = get_db()
    db.execute("DELETE FROM licenses WHERE id = ? AND user_id = ?", (license_id, user_id))
    db.commit()
    flash("License removed successfully.", "success")
    return redirect(url_for("user_detail", user_id=user_id))


@app.route("/users/create", methods=["GET", "POST"])
def create_user():
    if request.method == "POST":
        db = get_db()
        email = request.form.get("email", "").strip()
        name = request.form.get("name", "").strip()
        role = request.form.get("role", "Member")

        if not email or not name:
            flash("Email and name are required.", "error")
            return render_template("create_user.html", roles=ROLES)

        existing = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if existing:
            flash(f"User with email {email} already exists.", "error")
            return render_template("create_user.html", roles=ROLES)

        password = generate_password()
        db.execute(
            "INSERT INTO users (email, name, role, status, password_hash, created_at) VALUES (?, ?, ?, 'active', ?, ?)",
            (email, name, role, f"hashed_{password}", datetime.now().isoformat()),
        )
        db.commit()
        flash(f"User {name} ({email}) created successfully. Temporary password: {password}", "success")
        return redirect(url_for("users_list"))

    return render_template("create_user.html", roles=ROLES)


@app.route("/reset-db", methods=["POST"])
def reset_db():
    db_path = DB_PATH
    try:
        import os as _os
        if _os.path.exists(db_path):
            _os.remove(db_path)
        init_db()
        flash("Database reset to seed data successfully.", "success")
    except Exception as e:
        flash(f"Reset failed: {e}", "error")
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True, use_reloader=False, port=5001)
