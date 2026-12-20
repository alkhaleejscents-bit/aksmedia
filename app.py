import calendar
import os
import secrets
import sqlite3
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

import click
from flask import (
    Flask, abort, flash, g, redirect, render_template, request,
    send_from_directory, session, url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("CALENDAR_DATA", ROOT / "data")).resolve()
UPLOADS = DATA / "uploads"
TEAM_ZONE = ZoneInfo(os.environ.get("CALENDAR_TIMEZONE", "Asia/Riyadh"))

ROLES = {"admin", "manager", "creator"}
REVIEWERS = {"admin", "manager"}
CHANNELS = ("Instagram", "TikTok", "Facebook", "YouTube", "Snapchat", "Other")
STATUSES = {
    "pending": "In review",
    "changes": "Changes requested",
    "approved": "Approved · needs scheduling",
    "scheduled": "Scheduled",
    "published": "Published",
}
MEDIA_TYPES = {
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".png": ("image", "image/png"),
    ".webp": ("image", "image/webp"),
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".mov": ("video", "video/quicktime"),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'creator'))
);
CREATE TABLE IF NOT EXISTS invites (
    token TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('manager', 'creator')),
    expires TEXT NOT NULL,
    used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    campaign TEXT NOT NULL,
    channel TEXT NOT NULL,
    author INTEGER NOT NULL REFERENCES users(id),
    assignee INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL,
    scheduled TEXT NOT NULL DEFAULT '',
    published_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY,
    post INTEGER NOT NULL REFERENCES posts(id),
    author INTEGER NOT NULL REFERENCES users(id),
    caption_en TEXT NOT NULL,
    caption_ar TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY,
    revision INTEGER NOT NULL REFERENCES revisions(id),
    filename TEXT NOT NULL UNIQUE,
    original TEXT NOT NULL,
    kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    post INTEGER NOT NULL REFERENCES posts(id),
    actor INTEGER NOT NULL REFERENCES users(id),
    message TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    recipient INTEGER NOT NULL REFERENCES users(id),
    post INTEGER NOT NULL REFERENCES posts(id),
    message TEXT NOT NULL,
    seen INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS posts_schedule_index ON posts(status, scheduled);
CREATE INDEX IF NOT EXISTS revisions_post_index ON revisions(post, id);
CREATE INDEX IF NOT EXISTS notifications_user_index ON notifications(recipient, seen);
"""


def create_app():
    app = Flask(__name__)
    secret = os.environ.get("CALENDAR_SECRET")
    if not secret or len(secret) < 32:
        raise RuntimeError("Set CALENDAR_SECRET to a random string of at least 32 characters.")

    app.config.update(
        SECRET_KEY=secret,
        MAX_CONTENT_LENGTH=100 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("CALENDAR_HTTPS") == "1",
    )

    UPLOADS.mkdir(parents=True, exist_ok=True)
    with app.app_context():
        db().executescript(SCHEMA)

    @app.teardown_appcontext
    def close_db(_error):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    @app.before_request
    def load_session():
        if request.method == "POST":
            expected = session.get("csrf", "")
            supplied = request.form.get("csrf", "")
            if not expected or not secrets.compare_digest(expected, supplied):
                abort(400, "This form expired. Reload the page and try again.")

        user_id = session.get("uid")
        g.user = db().execute(
            "SELECT id, name, email, role FROM users WHERE id = ?", (user_id,)
        ).fetchone() if user_id else None

    @app.context_processor
    def template_context():
        return {
            "csrf": session.setdefault("csrf", secrets.token_urlsafe(24)),
            "channels": CHANNELS,
            "statuses": STATUSES,
            "reviewer": bool(g.get("user") and g.user["role"] in REVIEWERS),
            "zone": str(TEAM_ZONE),
            "weekday_names": list(calendar.day_abbr),
        }

    @app.after_request
    def set_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self'; img-src 'self' data:; "
            "media-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'"
        )
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.errorhandler(413)
    def too_large(_error):
        return render_template(
            "app.html", page="error", error="Keep each submission under 100 MB."
        ), 413

    @app.cli.command("init-admin")
    @click.option("--email", prompt=True)
    @click.option("--name", prompt=True)
    @click.password_option(confirmation_prompt=True)
    def init_admin(email, name, password):
        """Create the workspace's first super admin."""
        if db().execute("SELECT 1 FROM users").fetchone():
            raise click.ClickException("This workspace already has an account.")
        try:
            create_user(name, email, password, "admin")
            db().commit()
        except ValueError as error:
            raise click.ClickException(str(error)) from error
        click.echo("Super admin created.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Add fictional posts to a workspace after creating its first admin."""
        admin = db().execute(
            "SELECT id FROM users WHERE role = 'admin' ORDER BY id LIMIT 1"
        ).fetchone()
        if not admin or db().execute("SELECT 1 FROM posts").fetchone():
            raise click.ClickException("Create an admin and use a workspace with no posts.")
        user_id = admin["id"]
        today = datetime.now(TEAM_ZONE).date()
        samples = [
            ("Behind the scenes", "Studio Sessions", "Instagram", "pending", ""),
            ("Weekend collection Reel", "Weekend Edit", "Instagram", "scheduled",
             f"{today.isoformat()}T18:00"),
            ("Founder Q&A", "Studio Sessions", "TikTok", "approved", ""),
            ("Collection teaser", "Weekend Edit", "YouTube", "changes", ""),
        ]
        with db():
            for title, campaign, channel, status, scheduled in samples:
                cursor = db().execute(
                    """INSERT INTO posts (title, campaign, channel, author, assignee, status, scheduled)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (title, campaign, channel, user_id, user_id, status, scheduled),
                )
                post_id = cursor.lastrowid
                db().execute(
                    """INSERT INTO revisions (post, author, caption_en, caption_ar, created)
                       VALUES (?, ?, ?, ?, ?)""",
                    (post_id, user_id, f"Sample caption for {title}.", "", timestamp()),
                )
                log(post_id, user_id, "Demo post created.")
        click.echo("Four demo posts added.")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            user = db().execute(
                "SELECT * FROM users WHERE email = ?", (normalized_email(request.form.get("email", "")),)
            ).fetchone()
            if user and check_password_hash(user["password"], request.form.get("password", "")):
                session.clear()
                session["uid"] = user["id"]
                return redirect(url_for("dashboard"))
            flash("Email or password is incorrect.", "error")
        return render_template("app.html", page="login")

    @app.post("/logout")
    @signed_in
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/join/<token>", methods=["GET", "POST"])
    def join(token):
        invite = db().execute(
            "SELECT * FROM invites WHERE token = ? AND used = 0 AND expires > ?",
            (token, timestamp()),
        ).fetchone()
        if not invite:
            abort(404, "This invitation has expired or has already been used.")
        if request.method == "POST":
            try:
                with db():
                    claimed = db().execute(
                        "UPDATE invites SET used = 1 WHERE token = ? AND used = 0 AND expires > ?",
                        (token, timestamp()),
                    )
                    if claimed.rowcount != 1:
                        abort(409, "This invitation is no longer available.")
                    user_id = create_user(
                        request.form.get("name", ""), invite["email"],
                        request.form.get("password", ""), invite["role"],
                    )
            except (ValueError, sqlite3.IntegrityError) as error:
                flash(str(error) if isinstance(error, ValueError) else
                      "An account already exists for this email.", "error")
            else:
                session.clear()
                session["uid"] = user_id
                return redirect(url_for("dashboard"))

        return render_template("app.html", page="join", invite=invite)

    @app.get("/")
    @signed_in
    def dashboard():
        today = datetime.now(TEAM_ZONE).date()
        month_param = request.args.get("month", today.strftime("%Y-%m"))
        try:
            first = date.fromisoformat(f"{month_param}-01")
            if first.year < 2 or first.year > 9998:
                raise ValueError
        except ValueError:
            abort(400, "Choose a valid month.")

        month_key = first.strftime("%Y-%m")
        previous = (first - timedelta(days=1)).strftime("%Y-%m")
        following = (first.replace(day=28) + timedelta(days=4)).strftime("%Y-%m")
        channel = request.args.get("channel", "")
        assignee = request.args.get("assignee", "", type=str)
        campaign = request.args.get("campaign", "")
        posts = db().execute(
            """SELECT * FROM posts
               WHERE status IN ('scheduled', 'published') AND substr(scheduled, 1, 7) = ?
                 AND (? = '' OR channel = ?)
                 AND (? = '' OR CAST(assignee AS TEXT) = ?)
                 AND (? = '' OR campaign = ?)
               ORDER BY scheduled, id""",
            (month_key, channel, channel, assignee, assignee, campaign, campaign),
        ).fetchall()
        by_day = {}
        for post in posts:
            by_day.setdefault(int(post["scheduled"][8:10]), []).append(post)

        counts = {
            row["status"]: row["total"]
            for row in db().execute("SELECT status, COUNT(*) AS total FROM posts GROUP BY status")
        }
        campaigns = db().execute(
            "SELECT DISTINCT campaign FROM posts WHERE campaign <> '' ORDER BY campaign"
        ).fetchall()
        return render_template(
            "app.html", page="calendar", first=first, previous=previous, following=following,
            weeks=calendar.Calendar().monthdayscalendar(first.year, first.month),
            by_day=by_day, today=today, channel=channel, assignee=assignee,
            campaign=campaign, campaigns=campaigns, members=members(), counts=counts,
        )

    @app.get("/queue")
    @signed_in
    def queue():
        posts = db().execute(
            """SELECT posts.*, users.name AS author_name
               FROM posts JOIN users ON users.id = posts.author
               WHERE posts.status IN ('pending', 'changes', 'approved')
               ORDER BY CASE posts.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
                        posts.id DESC"""
        ).fetchall()
        return render_template("app.html", page="queue", posts=posts)

    @app.route("/posts/new", methods=["GET", "POST"])
    @signed_in
    def new_post():
        if request.method == "POST":
            try:
                title = field("title", 120, required=True)
                campaign = field("campaign", 120)
                channel = request.form.get("channel", "")
                if channel not in CHANNELS:
                    raise ValueError("Choose a channel.")
                assignee = get_assignee()
                scheduled = schedule_value()
                with post_write():
                    cursor = db().execute(
                        """INSERT INTO posts
                           (title, campaign, channel, author, assignee, status, scheduled)
                           VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
                        (title, campaign, channel, g.user["id"], assignee, scheduled),
                    )
                    post_id = cursor.lastrowid
                    add_revision(post_id, required_upload=True)
                    log(post_id, g.user["id"], "Submitted for approval.")
                    notify_reviewers(post_id, f"New submission: {title}")
                flash("Submitted for review.", "success")
                return redirect(url_for("post_detail", post_id=post_id))
            except ValueError as error:
                flash(str(error), "error")

        return render_template("app.html", page="new", members=members())

    @app.get("/posts/<int:post_id>")
    @signed_in
    def post_detail(post_id):
        post = get_post(post_id)
        revisions = db().execute(
            """SELECT revisions.*, users.name AS author_name
               FROM revisions JOIN users ON users.id = revisions.author
               WHERE post = ? ORDER BY revisions.id DESC""", (post_id,),
        ).fetchall()
        assets = db().execute(
            """SELECT media.* FROM media JOIN revisions ON revisions.id = media.revision
               WHERE revisions.post = ? ORDER BY media.id""", (post_id,),
        ).fetchall()
        media_by_revision = {}
        for asset in assets:
            media_by_revision.setdefault(asset["revision"], []).append(asset)
        events = db().execute(
            """SELECT activity.*, users.name FROM activity
               JOIN users ON users.id = activity.actor
               WHERE post = ? ORDER BY activity.id DESC""", (post_id,),
        ).fetchall()

        return render_template(
            "app.html", page="post", post=post, revisions=revisions,
            media_by_revision=media_by_revision, events=events, members=members(),
        )

    @app.post("/posts/<int:post_id>/action")
    @signed_in
    def post_action(post_id):
        actor = g.user["id"]
        reviewer = g.user["role"] in REVIEWERS
        action = request.form.get("action", "")

        try:
            with post_write():
                post = get_post(post_id)
                status = post["status"]
                if action == "revise":
                    if actor != post["author"]:
                        abort(403)
                    if status != "changes":
                        abort(409, "Revisions can be submitted after changes are requested.")
                    add_revision(post_id, required_upload=False)
                    db().execute("UPDATE posts SET status = 'pending' WHERE id = ?", (post_id,))
                    message = "Resubmitted for approval."
                    notify_reviewers(post_id, f"Revision ready: {post['title']}")
                elif action == "publish":
                    if not reviewer and actor != post["assignee"]:
                        abort(403)
                    if status != "scheduled":
                        abort(409, "Schedule this post before marking it published.")
                    link = field("published_url", 2000)
                    if link:
                        from urllib.parse import urlsplit
                        parsed = urlsplit(link)
                        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
                            raise ValueError("Enter a complete HTTP or HTTPS link.")
                    db().execute(
                        "UPDATE posts SET status = 'published', published_url = ? WHERE id = ?",
                        (link, post_id),
                    )
                    message = "Marked as published."
                elif action in {"approve", "changes", "schedule"}:
                    if not reviewer:
                        abort(403)
                    if action == "changes":
                        if status != "pending":
                            abort(409, "This post is no longer in review.")
                        message = f"Changes requested: {field('note', 2000, required=True)}"
                        db().execute("UPDATE posts SET status = 'changes' WHERE id = ?", (post_id,))
                        notify(post["author"], post_id, f"Changes requested: {post['title']}")
                    else:
                        allowed = {"pending"} if action == "approve" else {"approved", "scheduled"}
                        if status not in allowed:
                            abort(409, "This post's status has changed. Reload it and try again.")
                        supplied = schedule_value()
                        scheduled = (supplied or post["scheduled"]) if action == "approve" else supplied
                        if action == "schedule" and not scheduled:
                            raise ValueError("Choose a date and time.")
                        assignee = get_assignee()
                        new_status = "scheduled" if scheduled else "approved"
                        db().execute(
                            "UPDATE posts SET status = ?, scheduled = ?, assignee = ? WHERE id = ?",
                            (new_status, scheduled, assignee, post_id),
                        )
                        message = (
                            f"{'Approved' if action == 'approve' else 'Scheduled'} for "
                            f"{scheduled.replace('T', ' ')} ({TEAM_ZONE})."
                            if scheduled else "Approved. Awaiting a scheduled date."
                        )
                        for recipient in {post["author"], assignee}:
                            notify(recipient, post_id, f"{STATUSES[new_status]}: {post['title']}")
                else:
                    abort(400, "Unknown action.")
                log(post_id, actor, message)
        except ValueError as error:
            flash(str(error), "error")
        else:
            flash(message, "success")

        return redirect(url_for("post_detail", post_id=post_id))

    @app.get("/media/<int:media_id>")
    @signed_in
    def media_file(media_id):
        asset = db().execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
        if asset is None:
            abort(404)
        mime = MEDIA_TYPES[Path(asset["filename"]).suffix][1]
        return send_from_directory(
            UPLOADS, asset["filename"], mimetype=mime,
            as_attachment=request.args.get("download") == "1",
            download_name=asset["original"],
        )

    @app.route("/team", methods=["GET", "POST"])
    @signed_in
    def team():
        if g.user["role"] != "admin":
            abort(403)

        invite_link = None
        if request.method == "POST":
            email = normalized_email(request.form.get("email", ""))
            role = request.form.get("role", "")
            if not valid_email(email) or role not in {"manager", "creator"}:
                flash("Enter a valid email and choose a role.", "error")
            elif db().execute("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone():
                flash("This person is already on the team.", "error")
            else:
                token = secrets.token_urlsafe(32)
                expires = (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()
                with db():
                    db().execute("UPDATE invites SET used = 1 WHERE email = ? AND used = 0", (email,))
                    db().execute(
                        "INSERT INTO invites (token, email, role, expires) VALUES (?, ?, ?, ?)",
                        (token, email, role, expires),
                    )
                public_url = os.environ.get("CALENDAR_PUBLIC_URL", request.host_url).rstrip("/")
                invite_link = public_url + url_for("join", token=token)

        return render_template("app.html", page="team", members=members(), invite_link=invite_link)

    @app.get("/notifications")
    @signed_in
    def notifications():
        items = db().execute(
            "SELECT * FROM notifications WHERE recipient = ? ORDER BY id DESC LIMIT 100",
            (g.user["id"],),
        ).fetchall()
        return render_template("app.html", page="notifications", items=items)

    @app.post("/notifications/read")
    @signed_in
    def read_notifications():
        with db():
            db().execute("UPDATE notifications SET seen = 1 WHERE recipient = ?", (g.user["id"],))
        return redirect(url_for("notifications"))

    return app


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DATA / "calendar.sqlite3", timeout=10)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def signed_in(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def normalized_email(value):
    return value.strip().lower()


def valid_email(email):
    return (
        len(email) <= 254 and email.count("@") == 1
        and all(email.split("@")) and not any(c.isspace() for c in email)
    )


def create_user(name, email, password, role):
    name = name.strip()
    email = normalized_email(email)
    if not name or len(name) > 80 or not valid_email(email) or role not in ROLES:
        raise ValueError("Enter a name, a valid email and a valid role.")
    if not 12 <= len(password) <= 128:
        raise ValueError("Use a password between 12 and 128 characters.")
    cursor = db().execute(
        "INSERT INTO users (name, email, password, role) VALUES (?, ?, ?, ?)",
        (name, email, generate_password_hash(password), role),
    )
    return cursor.lastrowid


def members():
    return db().execute("SELECT id, name, email, role FROM users ORDER BY name").fetchall()


def get_post(post_id):
    post = db().execute(
        """SELECT posts.*, authors.name AS author_name, assignees.name AS assignee_name
           FROM posts JOIN users AS authors ON authors.id = posts.author
           JOIN users AS assignees ON assignees.id = posts.assignee
           WHERE posts.id = ?""", (post_id,),
    ).fetchone()
    if post is None:
        abort(404)
    return post


def field(name, maximum, required=False):
    value = request.form.get(name, "").strip()
    if len(value) > maximum or (required and not value):
        raise ValueError(f"Check the {name.replace('_', ' ')} field.")
    return value


def get_assignee():
    value = request.form.get("assignee", type=int)
    if not db().execute("SELECT id FROM users WHERE id = ?", (value,)).fetchone():
        raise ValueError("Choose a team member.")
    return value


def schedule_value():
    value = request.form.get("scheduled", "").strip()
    if not value:
        return ""
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M")
        if parsed.isoformat(timespec="minutes") != value or not 2 <= parsed.year <= 9998:
            raise ValueError
    except ValueError as error:
        raise ValueError("Enter a valid date and time.") from error
    return value


def log(post_id, actor, message):
    db().execute(
        "INSERT INTO activity (post, actor, message, created) VALUES (?, ?, ?, ?)",
        (post_id, actor, message, timestamp()),
    )


def notify(recipient, post_id, message):
    db().execute(
        "INSERT INTO notifications (recipient, post, message) VALUES (?, ?, ?)",
        (recipient, post_id, message),
    )


def notify_reviewers(post_id, message):
    db().execute(
        """INSERT INTO notifications (recipient, post, message)
           SELECT id, ?, ? FROM users WHERE role IN ('admin', 'manager')""",
        (post_id, message),
    )


from contextlib import contextmanager


@contextmanager
def post_write():
    """Keep database updates and newly written media together on request failure."""
    g.new_uploads = []
    try:
        db().execute("BEGIN IMMEDIATE")
        yield
        db().commit()
    except BaseException:
        db().rollback()
        for path in g.new_uploads:
            path.unlink(missing_ok=True)
        raise
    finally:
        del g.new_uploads


def add_revision(post_id, required_upload):
    caption_en = field("caption_en", 5000)
    caption_ar = field("caption_ar", 5000)
    uploads = [upload for upload in request.files.getlist("media") if upload.filename]

    if required_upload and not uploads:
        raise ValueError("Upload at least one creative.")
    if len(uploads) > 10:
        raise ValueError("Attach up to 10 files per submission.")

    prepared = []
    for upload in uploads:
        original = Path(upload.filename.replace("\\", "/")).name[:240]
        suffix = Path(original).suffix.lower()
        if suffix not in MEDIA_TYPES or not recognized_media(upload, suffix):
            raise ValueError("Use a valid JPG, PNG, WebP, MP4, WebM or MOV file.")
        prepared.append((upload, original, suffix))

    previous = db().execute(
        "SELECT id FROM revisions WHERE post = ? ORDER BY id DESC LIMIT 1", (post_id,)
    ).fetchone()
    cursor = db().execute(
        """INSERT INTO revisions (post, author, caption_en, caption_ar, created)
           VALUES (?, ?, ?, ?, ?)""",
        (post_id, g.user["id"], caption_en, caption_ar, timestamp()),
    )
    revision_id = cursor.lastrowid

    if not uploads and previous:
        prior_media = db().execute(
            "SELECT * FROM media WHERE revision = ?", (previous["id"],)
        ).fetchall()
        for asset in prior_media:
            import shutil
            filename = f"{uuid.uuid4().hex}{Path(asset['filename']).suffix}"
            target = UPLOADS / filename
            g.new_uploads.append(target)
            shutil.copyfile(UPLOADS / asset["filename"], target)
            db().execute(
                "INSERT INTO media (revision, filename, original, kind) VALUES (?, ?, ?, ?)",
                (revision_id, filename, asset["original"], asset["kind"]),
            )

    for upload, original, suffix in prepared:
        filename = f"{uuid.uuid4().hex}{suffix}"
        target = UPLOADS / filename
        g.new_uploads.append(target)
        upload.save(target)
        db().execute(
            "INSERT INTO media (revision, filename, original, kind) VALUES (?, ?, ?, ?)",
            (revision_id, filename, original, MEDIA_TYPES[suffix][0]),
        )


def recognized_media(upload, suffix):
    header = upload.stream.read(16)
    upload.stream.seek(0)
    if suffix in {".jpg", ".jpeg"}:
        return header.startswith(b"\xff\xd8\xff")
    if suffix == ".png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if suffix == ".webp":
        return header[:4] == b"RIFF" and header[8:12] == b"WEBP"
    if suffix == ".webm":
        return header.startswith(b"\x1a\x45\xdf\xa3")
    return header[4:8] in {b"ftyp", b"moov", b"mdat", b"wide"}
