import csv
import glob
import io
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sys
import tempfile
import time
import sqlite3
import unicodedata
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from urllib.parse import urlparse
import requests
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session, send_file
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

# Load .env (GOOGLE_BOOKS_API_KEY, etc.)
load_dotenv(os.getenv("HAUSLIB_ENV_FILE"))

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or os.urandom(32).hex()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30,
)

TAG_COLORS = {"blue", "green", "red", "yellow", "purple", "pink", "orange", "gray"}
STATUSES = {"unread": "Unread", "to_read": "To Read", "read": "Read"}

# ---- Access control: optional member (edit) + admin passwords ----
PUBLIC_ENDPOINTS = {"login", "logout", "static"}
VIEW_ONLY_ENDPOINTS = {"index", "book_page"}
PROXY_HEADERS = ("X-Forwarded-For", "Forwarded", "X-Real-Ip", "Cf-Connecting-Ip", "Tailscale-User-Login")

def app_password_hash() -> str:
    return get_setting("app_password_hash", os.getenv("APP_PASSWORD_HASH", ""))

def admin_password_hash() -> str:
    return get_setting("admin_password_hash", os.getenv("ADMIN_PASSWORD_HASH", ""))

def public_view() -> bool:
    return get_setting("public_view", os.getenv("PUBLIC_VIEW", "no")).lower() == "yes"

def is_local_request() -> bool:
    # Tunnels also connect from 127.0.0.1 but add forwarding headers
    if request.remote_addr not in ("127.0.0.1", "::1") or any(h in request.headers for h in PROXY_HEADERS):
        return False
    # A page from another site posting to localhost doesn't get local trust
    source = request.headers.get("Origin") or request.headers.get("Referer")
    return request.method in ("GET", "HEAD", "OPTIONS") or not source or same_origin(source)

def credential_stamp(role: str) -> str:
    # Changes when that role's password changes or "Log out all devices" bumps the epoch
    pw_hash = admin_password_hash() if role == "admin" else app_password_hash()
    msg = f"{role}|{pw_hash}|{get_setting('session_epoch', '0')}".encode()
    return hmac.new(app.secret_key.encode(), msg, hashlib.sha256).hexdigest()[:32]

def session_role() -> str | None:
    role = session.get("role")
    if role in ("member", "admin") and hmac.compare_digest(session.get("pwv", ""), credential_stamp(role)):
        return role
    return None

def start_session(role: str):
    session.clear()
    session["role"] = role
    session["pwv"] = credential_stamp(role)
    session.permanent = True

def is_admin() -> bool:
    return session_role() == "admin" or is_local_request()

def can_edit() -> bool:
    return not app_password_hash() or session_role() is not None or is_local_request()

# Named hosts the app answers to (IP literals, localhost and *.local are always allowed).
# The Pi setup adds its ts.net name / domain here.
ALLOWED_HOSTS = {h.strip().lower() for h in os.getenv("ALLOWED_HOSTS", "").split(",") if h.strip()}

def _hostname(netloc: str) -> str:
    netloc = (netloc or "").lower()
    if netloc.startswith("["):
        return netloc[1:netloc.find("]")]
    return netloc.rsplit(":", 1)[0] if netloc.count(":") == 1 else netloc

def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False

def host_allowed(host: str) -> bool:
    # Blocks DNS rebinding: an attacker's domain pointed at us has an unknown name
    return host == "localhost" or host.endswith(".local") or host in ALLOWED_HOSTS or _is_ip(host)

def same_origin(source: str) -> bool:
    # Exact host:port match only; any other localhost port or *.local name is another site
    netloc = urlparse(source).netloc.lower()
    return bool(netloc) and (netloc == request.host.lower() or netloc in ALLOWED_HOSTS)

@app.before_request
def check_host_and_origin():
    if not host_allowed(_hostname(request.host)):
        return "Unknown host", 400
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        source = request.headers.get("Origin") or request.headers.get("Referer")
        if source and source != "null" and not same_origin(source):
            return "Cross-site request blocked", 403
        if source == "null":
            return "Cross-site request blocked", 403
    return None

@app.before_request
def require_login():
    if "role" in session and not session_role():
        session.clear()
    if request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if request.endpoint and request.endpoint.startswith("admin"):
        if is_admin():
            return None
        if not admin_password_hash():
            return render_template("admin_locked.html"), 403
        return redirect(url_for("login", next=request.full_path if request.method == "GET" else None, admin=1))
    if can_edit():
        return None
    if public_view() and request.method == "GET" and request.endpoint in VIEW_ONLY_ENDPOINTS:
        return None
    if request.endpoint in ("lookup_isbn_route", "search_api") or (request.endpoint or "").startswith("api_"):
        return jsonify({"error": "Log in to make changes."}), 401
    return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))

@app.context_processor
def inject_auth():
    return {
        "auth_enabled": bool(app_password_hash() or admin_password_hash()),
        "logged_in": session_role() is not None,
        "can_edit": can_edit(),
        "is_admin": is_admin(),
    }

_failed_logins = {"count": 0}

@app.route("/login", methods=["GET", "POST"])
def login():
    if not (app_password_hash() or admin_password_hash()):
        return redirect(url_for("index"))
    error = None
    if request.method == "POST":
        password = request.form.get("password", "")
        role = None
        if admin_password_hash() and check_password_hash(admin_password_hash(), password):
            role = "admin"
        elif app_password_hash() and check_password_hash(app_password_hash(), password):
            role = "member"
        if role:
            start_session(role)
            _failed_logins["count"] = 0
            nxt = request.form.get("next", "")
            safe = nxt.startswith("/") and not nxt.startswith(("//", "/\\")) and "\\" not in nxt
            return redirect(nxt if safe else url_for("index"))
        _failed_logins["count"] += 1
        time.sleep(min(_failed_logins["count"], 10))
        error = "Wrong password."
    return render_template("login.html", error=error, next=request.args.get("next", ""),
                           admin=request.args.get("admin") == "1")

@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))

# ---- API key from env ----
GOOGLE_BOOKS_API_KEY = os.getenv("GOOGLE_BOOKS_API_KEY", "")
if not GOOGLE_BOOKS_API_KEY:
    print("[INFO] No GOOGLE_BOOKS_API_KEY; searching Open Library.", file=sys.stderr)

APP_DIR = os.path.dirname(os.path.abspath(__file__))

# Database path - HAUSLIB_DB overrides (Pi keeps data outside the checkout)
DB_PATH = os.getenv("HAUSLIB_DB") or os.path.join(APP_DIR, "library.db")

# Upload configuration
UPLOAD_FOLDER = os.path.join(APP_DIR, 'static', 'uploads')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size

# Ensure upload folder exists
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# ---------------- DB helpers ----------------
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn

def _migrate_1_baseline(cur):
    # The schema before versioned migrations, from fresh or from any older ad-hoc state
    cur.execute("""
    CREATE TABLE IF NOT EXISTS books (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        author TEXT NOT NULL,
        genre TEXT,
        status TEXT DEFAULT 'unread',
        added_date TEXT,
        tags TEXT,
        cover_url TEXT,
        isbn TEXT UNIQUE
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS shelves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS shelf_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        shelf_id INTEGER NOT NULL,
        book_id INTEGER NOT NULL,
        UNIQUE(shelf_id, book_id),
        FOREIGN KEY(shelf_id) REFERENCES shelves(id) ON DELETE CASCADE,
        FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
    )
    """)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS book_tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        book_id INTEGER NOT NULL,
        tag_name TEXT NOT NULL,
        color TEXT DEFAULT 'gray',
        UNIQUE(book_id, tag_name),
        FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE
    )
    """)
    cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    book_cols = {row[1] for row in cur.execute("PRAGMA table_info(books)")}
    if "edition" not in book_cols:
        cur.execute("ALTER TABLE books ADD COLUMN edition TEXT DEFAULT 'US'")
    if "added_via" not in book_cols:
        cur.execute("ALTER TABLE books ADD COLUMN added_via TEXT")
        cur.execute("UPDATE books SET added_via = 'import' WHERE added_date IS NOT NULL")
    if "release_date" not in book_cols:
        cur.execute("ALTER TABLE books ADD COLUMN release_date TEXT")
    if "finished_date" not in book_cols:
        cur.execute("ALTER TABLE books ADD COLUMN finished_date TEXT")
    # Rows left behind while foreign keys were off
    cur.execute("DELETE FROM shelf_items WHERE book_id NOT IN (SELECT id FROM books) OR shelf_id NOT IN (SELECT id FROM shelves)")
    cur.execute("DELETE FROM book_tags WHERE book_id NOT IN (SELECT id FROM books)")

def _migrate_2_loans(cur):
    cur.execute("""
    CREATE TABLE loans (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
        borrower TEXT NOT NULL,
        lent_date TEXT NOT NULL,
        due_date TEXT,
        returned_date TEXT,
        note TEXT
    )
    """)
    cur.execute("CREATE INDEX loans_book ON loans(book_id)")
    cur.execute("CREATE UNIQUE INDEX loans_one_open ON loans(book_id) WHERE returned_date IS NULL")

MIGRATIONS = [
    (1, _migrate_1_baseline),
    (2, _migrate_2_loans),
]
SCHEMA_VERSION = MIGRATIONS[-1][0]

def migrate(conn) -> list[int]:
    """Apply each pending migration once, in its own transaction. Returns the versions applied."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    pending = [(v, step) for v, step in MIGRATIONS if v > current]
    if pending and conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'books'").fetchone():
        os.makedirs(BACKUP_DIR, exist_ok=True)
        snapshot_db(os.path.join(BACKUP_DIR, f"before-migrate-v{current}-{datetime.now():%Y-%m-%d-%H%M%S}.db"))
    conn.isolation_level = None
    for version, step in pending:
        cur = conn.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            # Another worker may have migrated while this one waited for the lock
            if conn.execute("PRAGMA user_version").fetchone()[0] >= version:
                cur.execute("ROLLBACK")
                continue
            step(cur)
            cur.execute(f"PRAGMA user_version = {int(version)}")
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK")
            raise
    conn.isolation_level = ""
    return [v for v, _ in pending]

def ensure_schema():
    conn = get_db()
    if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO shelves(name) VALUES ('Library')")
    cur.execute("INSERT OR IGNORE INTO shelves(name) VALUES ('Wishlist')")
    # Link any existing books to Library if not already
    library_id = cur.execute("SELECT id FROM shelves WHERE name='Library'").fetchone()[0]
    cur.execute("""
        INSERT OR IGNORE INTO shelf_items(shelf_id, book_id)
        SELECT ?, b.id FROM books b
        WHERE NOT EXISTS (
            SELECT 1 FROM shelf_items si WHERE si.book_id = b.id AND si.shelf_id = ?
        )
    """, (library_id, library_id))
    conn.commit()
    conn.close()

DEFAULT_LIBRARY_NAME = os.getenv("LIBRARY_NAME", "My Library")

def get_setting(key: str, default: str = "") -> str:
    conn = get_db()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row[0] if row and row[0] is not None else default

def set_setting(key: str, value: str | None):
    conn = get_db()
    conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    conn.commit()
    conn.close()

def get_library_name() -> str:
    return get_setting("library_name") or DEFAULT_LIBRARY_NAME

def google_api_key() -> str:
    return get_setting("google_books_api_key") or GOOGLE_BOOKS_API_KEY

@app.context_processor
def inject_library_name():
    return {"library_name": get_library_name()}

# --------------- utils ----------------
def best_cover(url: str | None) -> str:
    if not url:
        return ""
    u = url.replace("http://", "https://").replace("zoom=1", "zoom=2").replace("&edge=curl", "")
    return u

def parse_gbook_item(item):
    vi = item.get("volumeInfo", {}) or {}
    image = (vi.get("imageLinks") or {}).get("thumbnail") or (vi.get("imageLinks") or {}).get("smallThumbnail")
    authors = vi.get("authors") or []
    cats = vi.get("categories") or []
    # prefer real ISBN
    isbn = None
    for ident in vi.get("industryIdentifiers", []) or []:
        if ident.get("type") in ("ISBN_13", "ISBN_10"):
            isbn = ident.get("identifier")
            break
    if not isbn:
        isbn = item.get("id")

    return {
        "isbn": isbn,
        "title": vi.get("title", "Untitled"),
        "author": ", ".join(authors) if authors else "Unknown Author",
        "genre": ", ".join(cats) if cats else "Unknown",
        "cover_url": best_cover(image),
    }

def google_books(query: str, edition: str = "US", max_results: int = 12) -> list[dict]:
    params = {
        "q": query,
        "langRestrict": "en",
        "printType": "books",
        "country": edition,
        "maxResults": max_results,
    }
    if not google_api_key():
        return []
    params["key"] = google_api_key()
    try:
        r = requests.get("https://www.googleapis.com/books/v1/volumes", params=params, timeout=10)
        if not r.ok:
            print(f"[WARN] Google Books HTTP {r.status_code}", file=sys.stderr)
            return []
        return [parse_gbook_item(item) for item in r.json().get("items", [])]
    except Exception as e:
        print(f"[WARN] Google Books request failed: {e}")
        return []

def open_library_search(query: str, max_results: int = 12) -> list[dict]:
    try:
        r = requests.get(
            "https://openlibrary.org/search.json",
            params={"q": query, "limit": max_results, "fields": "title,author_name,isbn,cover_i,subject,key"},
            timeout=10,
        )
        if not r.ok:
            return []
        results = []
        for doc in r.json().get("docs", []):
            isbns = doc.get("isbn") or []
            isbn = next((i for i in isbns if len(i) == 13), isbns[0] if isbns else doc.get("key", ""))
            cover = f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg" if doc.get("cover_i") else ""
            results.append({
                "isbn": isbn,
                "title": doc.get("title", "Untitled"),
                "author": ", ".join(doc.get("author_name") or []) or "Unknown Author",
                "genre": ", ".join((doc.get("subject") or [])[:2]) or "Unknown",
                "cover_url": cover,
            })
        return results
    except Exception:
        return []

def normalize_title(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().replace("&", "and")
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return re.sub(r"^(the|a|an) ", "", s)

def title_variants(title: str) -> list[str]:
    # "Vanishing Half, The" / "Finlay Donovan 1: Killing It" -> searchable titles
    t = (title or "").strip()
    m = re.match(r"^(.*?),\s*(the|a|an)\b(.*)$", t, re.I)
    if m:
        t = f"{m.group(2)} {m.group(1)}{m.group(3)}"
    variants = [t]
    if ":" in t:
        head, tail = t.split(":", 1)
        variants += [tail.strip(), head.strip()]
    variants.append(re.sub(r"\s*\d+\s*:", "", t))
    return list(dict.fromkeys(v for v in variants if v))

def author_surname(author: str) -> str:
    author = (author or "").split(",")[0] if "," in (author or "") else (author or "")
    parts = author.split()
    return parts[-1] if parts else ""

GENERIC_SUBTITLE = re.compile(r"^(a |an )?([a-z ]+ )?(novel|novella|memoir|thriller|mystery|romance|story|stories|poems|essays)$")

def _fold(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower())

def _title_parts(title: str) -> tuple[str, str, str]:
    t = title_variants(title)[0]
    head, _, tail = t.partition(":")
    return normalize_title(t), normalize_title(head) if tail else "", normalize_title(tail)

def title_match_strength(a: str, b: str) -> int:
    # 2 = same book, 1 = one title is the other's half (could be a different book in a series)
    pa, pb = _title_parts(a), _title_parts(b)
    if pa[0] and pa[0] == pb[0]:
        return 2
    for x, y in ((pa, pb), (pb, pa)):
        if y[1] and x[0] in (y[1], y[2]):
            leftover = y[2] if x[0] == y[1] else y[1]
            return 2 if GENERIC_SUBTITLE.match(leftover) else 1
    return 0

def same_author(a: str, b: str) -> bool:
    sa, sb = _fold(author_surname(a)), _fold(author_surname(b))
    if not sa or not sb or "unknown" in (sa, sb):
        return False
    return sa in _fold(b) or sb in _fold(a)

def find_owned_book(conn, title: str, author: str) -> tuple[sqlite3.Row | None, bool]:
    """Best owned match for a title/author: (row, sure). sure=False means ask the user."""
    maybe = None
    for row in conn.execute("SELECT * FROM books ORDER BY id"):
        strength = title_match_strength(title, row["title"])
        if not strength:
            continue
        author_ok = same_author(author, row["author"])
        if strength == 2 and author_ok:
            return row, True
        if maybe is None and (strength == 2 or author_ok):
            maybe = row
    return maybe, False

def backfill_isbn(conn, book_id: int, isbn: str | None) -> bool:
    if not isbn or conn.execute("SELECT 1 FROM books WHERE isbn = ?", (isbn,)).fetchone():
        return False
    cur = conn.execute("UPDATE books SET isbn = ? WHERE id = ? AND (isbn IS NULL OR isbn = '')", (isbn, book_id))
    return cur.rowcount > 0

def find_book_match(title: str, author: str) -> dict | None:
    # Exact title match only, so a wrong cover is never used
    surname = author_surname(author)
    for variant in title_variants(title):
        for params in ({"title": variant, "author": surname}, {"title": variant}):
            try:
                r = requests.get(
                    "https://openlibrary.org/search.json",
                    params={**params, "limit": 5, "fields": "title,author_name,isbn,cover_i,subject"},
                    timeout=10,
                )
                docs = r.json().get("docs", []) if r.ok else []
            except Exception:
                docs = []
            for doc in docs:
                authors = " ".join(doc.get("author_name") or []).lower()
                if normalize_title(doc.get("title")) != normalize_title(variant) or not doc.get("cover_i"):
                    continue
                if surname and surname.lower() not in authors:
                    continue
                isbns = doc.get("isbn") or []
                return {
                    "isbn": next((i for i in isbns if len(i) == 13), ""),
                    "cover_url": f"https://covers.openlibrary.org/b/id/{doc['cover_i']}-L.jpg",
                }
    for result in google_books(f"intitle:{title_variants(title)[0]} inauthor:{surname}", max_results=5):
        if normalize_title(result["title"]) in map(normalize_title, title_variants(title)) and result["cover_url"]:
            return result
    return None

def search_books(query: str, edition: str = "US", max_results: int = 12) -> list[dict]:
    return google_books(query, edition, max_results) or open_library_search(query, max_results)

def normalize_isbn(raw: str) -> str | None:
    s = re.sub(r"[^0-9Xx]", "", raw or "").upper()
    if len(s) == 13 and s.isdigit():
        return s
    if len(s) == 10 and s[:9].isdigit():
        return s
    return None

def isbn10_to_13(isbn10: str) -> str:
    core = "978" + isbn10[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    return core + str((10 - total % 10) % 10)

def open_library_cover_for_isbn(isbn: str) -> str:
    url = f"https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg"
    try:
        r = requests.head(url + "?default=false", timeout=10, allow_redirects=True)
        return url if r.ok else ""
    except Exception:
        return ""

def lookup_isbn(isbn: str) -> dict | None:
    isbn13 = isbn10_to_13(isbn) if len(isbn) == 10 else isbn
    for result in google_books(f"isbn:{isbn}", max_results=1):
        result["isbn"] = isbn13
        result["cover_url"] = result["cover_url"] or open_library_cover_for_isbn(isbn13)
        return result
    try:
        r = requests.get(
            "https://openlibrary.org/api/books",
            params={"bibkeys": f"ISBN:{isbn}", "format": "json", "jscmd": "data"},
            timeout=10,
        )
        data = r.json() if r.ok else {}
    except Exception:
        data = {}
    book = data.get(f"ISBN:{isbn}")
    if not book:
        return None
    subjects = [s.get("name", "") for s in book.get("subjects", [])][:2]
    return {
        "isbn": isbn13,
        "title": book.get("title", "Untitled"),
        "author": ", ".join(a.get("name", "") for a in book.get("authors", [])) or "Unknown Author",
        "genre": ", ".join(subjects) or "Unknown",
        "cover_url": (book.get("cover") or {}).get("large", ""),
    }

def add_book_to_shelf(shelf_id, isbn, title, author, genre, cover_url, edition="US", added_via="search",
                      release_date=None, force_new=False):
    conn = get_db()
    cur = conn.cursor()
    book_id = None
    if isbn:
        cur.execute("SELECT id FROM books WHERE isbn = ?", (isbn,))
        row = cur.fetchone()
        if row:
            book_id = row[0]
            # Only fill gaps, so edits and uploaded covers survive a re-scan
            cur.execute(
                "UPDATE books SET genre = COALESCE(NULLIF(genre, ''), ?), cover_url = COALESCE(NULLIF(cover_url, ''), ?) "
                "WHERE id = ?", (genre, cover_url or "", book_id),
            )
    if book_id is None:
        row, sure = (None, False) if force_new else find_owned_book(conn, title, author)
        if row and sure:
            book_id = row["id"]
            backfill_isbn(conn, book_id, isbn)
        else:
            cur.execute(
                "INSERT INTO books (title, author, genre, status, added_date, added_via, cover_url, isbn, edition, release_date) "
                "VALUES (?, ?, ?, 'unread', date('now', 'localtime'), ?, ?, ?, ?, ?)",
                (title, author, genre, added_via, cover_url, isbn or None, edition, release_date or None),
            )
            book_id = cur.lastrowid

    cur.execute("INSERT OR IGNORE INTO shelf_items(shelf_id, book_id) VALUES (?,?)", (shelf_id, book_id))
    already = cur.rowcount == 0
    conn.commit()
    conn.close()
    return book_id, already

def get_shelves():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM shelves ORDER BY name")
    shelves = cur.fetchall()
    conn.close()
    return shelves

def get_default_shelf_id():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id FROM shelves WHERE name='Library'")
    sid = cur.fetchone()[0]
    conn.close()
    return sid

# --------------- routes ----------------
@app.route("/", methods=["GET"])
def index():
    shelf_id = request.args.get("shelf", type=int) or get_default_shelf_id()
    sort_by = request.args.get("sort", "recent")  # recent, title, author
    tag_filter = request.args.get("tag", "").strip()
    via_filter = request.args.get("via", "").strip()
    status_filter = request.args.get("status", "").strip()
    if status_filter not in STATUSES:
        status_filter = ""
    lent_filter = request.args.get("lent") == "1"

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM shelves WHERE id = ?", (shelf_id,))
    active_shelf = cur.fetchone()
    if not active_shelf:
        conn.close()
        flash("Shelf not found. Showing Library.", "warning")
        return redirect(url_for("index"))

    # Determine sort order
    if sort_by == "title":
        order_clause = "ORDER BY b.title ASC"
    elif sort_by == "added":
        order_clause = "ORDER BY b.added_date IS NULL, b.added_date DESC, b.id DESC"
    elif sort_by == "finished":
        order_clause = "ORDER BY b.finished_date IS NULL, b.finished_date DESC, b.id DESC"
    elif sort_by == "lent" and lent_filter:
        order_clause = "ORDER BY (SELECT lent_date FROM loans l WHERE l.book_id = b.id AND l.returned_date IS NULL) ASC"
    elif sort_by == "author":
        # Extract last name for sorting (last word in author field)
        order_clause = "ORDER BY SUBSTR(b.author, INSTR(b.author, ' ') + 1) ASC, b.author ASC"
    else:  # recent
        order_clause = "ORDER BY b.id DESC"

    # To Read / Read / Lent out are lists across every shelf, unless a shelf is picked too
    all_shelves = bool(status_filter or lent_filter) and not request.args.get("shelf", type=int)
    where, params = (["1"], []) if all_shelves else (["si.shelf_id = ?"], [shelf_id])
    if tag_filter:
        where.append("EXISTS (SELECT 1 FROM book_tags bt WHERE bt.book_id = b.id AND bt.tag_name = ?)")
        params.append(tag_filter)
    if via_filter:
        where.append("COALESCE(b.added_via, 'unknown') = ?")
        params.append(via_filter)
    if status_filter:
        where.append("COALESCE(b.status, 'unread') = ?")
        params.append(status_filter)
    if lent_filter:
        where.append("EXISTS (SELECT 1 FROM loans l WHERE l.book_id = b.id AND l.returned_date IS NULL)")
    join = "" if all_shelves else "JOIN shelf_items si ON si.book_id = b.id"
    cur.execute(f"""
        SELECT b.* FROM books b
        {join}
        WHERE {" AND ".join(where)}
        {order_clause}
    """, params)

    books = cur.fetchall()
    
    # Get all unique tags from books on this shelf
    cur.execute("""
        SELECT DISTINCT bt.tag_name FROM book_tags bt
        JOIN shelf_items si ON si.book_id = bt.book_id
        WHERE si.shelf_id = ?
        ORDER BY bt.tag_name
    """, (shelf_id,))
    all_tags = [row[0] for row in cur.fetchall()]

    cur.execute("""
        SELECT COALESCE(b.added_via, 'unknown') AS via, COUNT(*) FROM books b
        JOIN shelf_items si ON si.book_id = b.id
        WHERE si.shelf_id = ?
        GROUP BY via ORDER BY via
    """, (shelf_id,))
    via_counts = cur.fetchall()

    status_counts = dict(cur.execute("SELECT COALESCE(status, 'unread'), COUNT(*) FROM books GROUP BY 1").fetchall())
    shelf_counts = dict(cur.execute("SELECT shelf_id, COUNT(*) FROM shelf_items GROUP BY shelf_id").fetchall())
    loans = {r["book_id"]: r for r in cur.execute("SELECT * FROM loans WHERE returned_date IS NULL")}
    
    # Get ALL unique tags in the library for tag selection
    cur.execute("""
        SELECT DISTINCT tag_name, color FROM book_tags
        ORDER BY tag_name
    """)
    library_tags = cur.fetchall()
    
    # Get tags for each book
    book_tags = {}
    for book in books:
        cur.execute("""
            SELECT tag_name, color FROM book_tags
            WHERE book_id = ?
            ORDER BY tag_name
        """, (book['id'],))
        book_tags[book['id']] = cur.fetchall()
    
    conn.close()

    shelves = get_shelves()
    return render_template("index.html", books=books, results=[], shelves=shelves, active_shelf=active_shelf, sort_by=sort_by, tag_filter=tag_filter, via_filter=via_filter, via_counts=via_counts, status_filter=status_filter, status_counts=status_counts, shelf_counts=shelf_counts, lent_filter=lent_filter, loans=loans, all_shelves=all_shelves, statuses=STATUSES, all_tags=all_tags, book_tags=book_tags, library_tags=library_tags, today=date.today().isoformat())

@app.route("/search", methods=["POST"])
def search():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    query = request.form.get("query", "").strip()
    edition = request.form.get("edition", "US").strip()
    results = []

    if query:
        results = search_books(query, edition)

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM shelves WHERE id = ?", (shelf_id,))
    active_shelf = cur.fetchone()
    cur.execute("""
        SELECT b.* FROM books b
        JOIN shelf_items si ON si.book_id = b.id
        WHERE si.shelf_id = ?
        ORDER BY b.id DESC
    """, (shelf_id,))
    books = cur.fetchall()
    conn.close()

    shelves = get_shelves()
    return render_template(
        "index.html",
        books=books,
        results=results,
        query=query,
        shelves=shelves,
        active_shelf=active_shelf
    )

@app.route("/search_api", methods=["POST"])
def search_api():
    """API endpoint for AJAX search"""
    query = request.form.get("query", "").strip()
    edition = request.form.get("edition", "US").strip()
    results = []

    if query:
        results = search_books(query, edition)

    return jsonify({"results": results})

@app.route("/add", methods=["POST"])
def add():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    isbn = request.form.get("isbn")
    title = request.form.get("title")
    author = request.form.get("author")
    genre = request.form.get("genre")
    cover_url = request.form.get("cover_url") or ""
    edition = request.form.get("edition", "US")

    if not (isbn and title and author):
        flash("Missing book data.", "warning")
        return redirect(url_for("index", shelf=shelf_id))

    add_book_to_shelf(shelf_id, isbn, title, author, genre, cover_url, edition)
    flash("Book added to shelf.", "success")
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/add_manual", methods=["POST"])
def add_manual():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    title = request.form.get("title", "").strip()
    author = request.form.get("author", "").strip()
    if not (title and author):
        flash("Title and author are required.", "warning")
        return redirect(url_for("index", shelf=shelf_id))

    release_date = request.form.get("release_date", "").strip() or None
    if release_date:
        try:
            datetime.strptime(release_date, "%Y-%m-%d")
        except ValueError:
            release_date = None

    isbn = normalize_isbn(request.form.get("isbn", ""))
    if isbn and len(isbn) == 10:
        isbn = isbn10_to_13(isbn)
    cover_url = request.form.get("cover_url", "").strip()
    if cover_url and not cover_url.startswith(("https://", "http://")):
        cover_url = ""
    if not cover_url and isbn:
        cover_url = open_library_cover_for_isbn(isbn)

    book_id, _ = add_book_to_shelf(
        shelf_id, isbn, title, author, request.form.get("genre", "").strip() or None,
        cover_url, added_via="manual", release_date=release_date,
    )

    file = request.files.get("cover_file")
    if file and file.filename and allowed_file(file.filename):
        ext = file.filename.rsplit('.', 1)[1].lower()
        filename = f"book_{book_id}.{ext}"
        file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
        conn = get_db()
        conn.execute("UPDATE books SET cover_url = ? WHERE id = ?", (f"/static/uploads/{filename}", book_id))
        conn.commit()
        conn.close()

    flash(f"Added \"{title}\".", "success")
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/delete/<int:book_id>", methods=["POST"])
def delete_from_shelf(book_id: int):
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM shelf_items WHERE shelf_id = ? AND book_id = ?", (shelf_id, book_id))
    conn.commit()
    conn.close()
    flash("Removed from shelf.", "success")
    return redirect(url_for("index", shelf=shelf_id))

def fetch_cover_for_book(title, author):
    """Fetch cover URL from Google Books API"""
    match = find_book_match(title, author)
    return match["cover_url"] if match else ""
    return ""

def fetch_covers_parallel(books) -> dict:
    with ThreadPoolExecutor(max_workers=8) as pool:
        urls = pool.map(lambda b: fetch_cover_for_book(b[1], b[2]), books)
        return {b[0]: url for b, url in zip(books, urls) if url}

# --------------- import ----------------
READ_STATUS_MAP = {"read": "read", "to-read": "to_read", "currently-reading": "to_read", "paused": "to_read"}
EXCLUSIVE_SHELVES = {"read", "to-read", "currently-reading"}

def _cell(row: dict, key: str) -> str:
    v = (row.get(key) or "").strip()
    # Undo the formula guard our CSV export adds
    return v[1:] if v.startswith("'") and v[1:2] in ("=", "+", "-", "@") else v

def _split(v: str, sep: str = ",") -> list[str]:
    return [p.strip() for p in (v or "").split(sep) if p.strip()]

def parse_date(v: str) -> str | None:
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime((v or "").strip()[:10], fmt).date().isoformat()
        except ValueError:
            pass
    return None

def import_format(headers) -> str | None:
    h = set(headers or [])
    if "Exclusive Shelf" in h:
        return "goodreads"  # also hauslib's own CSV export
    if "Read Status" in h and "Authors" in h:
        return "storygraph"
    if "Title" in h and h & {"Author", "Author F.", "Author L. Name"}:
        return "simple"
    return None

def parse_import_row(row: dict, fmt: str) -> dict | None:
    g = lambda k: _cell(row, k)
    title = g("Title")[:300]
    if not title:
        return None
    if fmt == "goodreads":
        author = g("Author")
        isbn = normalize_isbn(g("ISBN13")) or normalize_isbn(g("ISBN"))
        status = READ_STATUS_MAP.get(g("Exclusive Shelf").lower(), "unread")
        tags = [t for t in _split(g("Bookshelves")) if t.lower() not in EXCLUSIVE_SHELVES]
        added, finished = parse_date(g("Date Added")), parse_date(g("Date Read"))
    elif fmt == "storygraph":
        author = g("Authors")
        isbn = normalize_isbn(g("ISBN/UID"))
        status = READ_STATUS_MAP.get(g("Read Status").lower(), "unread")
        tags = _split(g("Tags"))
        added, finished = parse_date(g("Date Added")), parse_date(g("Last Date Read"))
    else:
        author = g("Author") or " ".join(p for p in (g("Author F."), g("Author L. Name")) if p)
        isbn = normalize_isbn(g("ISBN"))
        status, tags, added, finished = "unread", [], None, None
    if isbn and len(isbn) == 10:
        isbn = isbn10_to_13(isbn)
    cover = g("Cover URL")
    return {
        "title": title,
        "author": author[:200] or "Unknown Author",
        "isbn": isbn,
        "status": status,
        "tags": list(dict.fromkeys(t[:50] for t in tags))[:20],
        "lists": _split(g("Lists"), ";")[:20],
        "genre": g("Genre")[:100] or None,
        "cover_url": cover if cover.startswith(("https://", "/static/uploads/")) else "",
        "added_date": added,
        "finished_date": finished if status == "read" else None,
    }

def parse_import_csv(data: bytes) -> tuple[str | None, list[dict], int]:
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace"), newline=""))
    fmt = import_format(reader.fieldnames)
    if not fmt:
        return None, [], 0
    rows, skipped = [], 0
    for raw in reader:
        row = parse_import_row(raw, fmt)
        if row:
            rows.append(row)
        else:
            skipped += 1
    return fmt, rows, skipped

def _tag_color(conn, name: str) -> str:
    row = conn.execute("SELECT color FROM book_tags WHERE tag_name = ? LIMIT 1", (name,)).fetchone()
    return row[0] if row else "gray"

def run_import(conn, rows: list[dict], shelf_id: int, separate: set[int]) -> dict:
    """Apply rows in the open transaction; the caller commits or rolls back (dry run)."""
    shelves = {r["name"].lower(): r["id"] for r in conn.execute("SELECT id, name FROM shelves")}
    result = {"new": [], "existing": [], "unsure": []}
    for i, r in enumerate(rows):
        match, sure = None, False
        if r["isbn"]:
            match = conn.execute("SELECT * FROM books WHERE isbn = ?", (r["isbn"],)).fetchone()
            sure = match is not None
        if not match:
            match, sure = find_owned_book(conn, r["title"], r["author"])
        if match and not sure:
            result["unsure"].append({**r, "i": i, "match_title": match["title"], "match_author": match["author"]})
            if i in separate:
                match = None
        if match:
            book_id = match["id"]
            backfill_isbn(conn, book_id, r["isbn"])
            conn.execute(
                "UPDATE books SET genre = COALESCE(NULLIF(genre, ''), ?), cover_url = COALESCE(NULLIF(cover_url, ''), ?) "
                "WHERE id = ?", (r["genre"], r["cover_url"], book_id))
            if match["status"] in (None, "unread") and r["status"] != "unread":
                set_status(conn, book_id, r["status"], r["finished_date"])
            if sure:
                result["existing"].append({**r, "id": book_id, "match_title": match["title"]})
        else:
            cur = conn.execute(
                "INSERT INTO books (title, author, genre, status, added_date, added_via, cover_url, isbn, finished_date) "
                "VALUES (?, ?, ?, ?, COALESCE(?, date('now', 'localtime')), 'import', ?, ?, ?)",
                (r["title"], r["author"], r["genre"], r["status"], r["added_date"], r["cover_url"], r["isbn"],
                 r["finished_date"]))
            book_id = cur.lastrowid
            result["new"].append({**r, "id": book_id})
        for tag in r["tags"]:
            conn.execute("INSERT OR IGNORE INTO book_tags (book_id, tag_name, color) VALUES (?, ?, ?)",
                         (book_id, tag, _tag_color(conn, tag)))
        targets = [shelves[n.lower()] for n in r["lists"] if n.lower() in shelves] or [shelf_id]
        conn.executemany("INSERT OR IGNORE INTO shelf_items(shelf_id, book_id) VALUES (?, ?)",
                         [(s, book_id) for s in targets])
    return result

def _import_file(token: str) -> str:
    return os.path.join(tempfile.gettempdir(), f"hauslib-import-{token}.json")

def _fetch_import_covers(books: list[dict]) -> dict:
    def one(b):
        return (b["isbn"] and open_library_cover_for_isbn(b["isbn"])) or fetch_cover_for_book(b["title"], b["author"])
    with ThreadPoolExecutor(max_workers=8) as pool:
        return {b["id"]: url for b, url in zip(books, pool.map(one, books)) if url}

FORMAT_NAMES = {"goodreads": "Goodreads", "storygraph": "StoryGraph", "simple": "CSV"}

@app.route("/import_csv", methods=["POST"])
def import_csv():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    file = request.files.get("csv_file")
    if not file or not file.filename:
        flash("No file selected.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    fmt, rows, skipped = parse_import_csv(file.stream.read())
    if not fmt:
        flash("That doesn't look like a Goodreads or StoryGraph export, or a CSV with Title and Author columns.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    if not rows:
        flash("No books found in that file.", "warning")
        return redirect(url_for("index", shelf=shelf_id))
    for old in glob.glob(_import_file("*")):
        if time.time() - os.path.getmtime(old) > 86400:
            os.unlink(old)
    token = secrets.token_urlsafe(16)
    with os.fdopen(os.open(_import_file(token), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        json.dump({"fmt": fmt, "rows": rows, "skipped": skipped, "shelf_id": shelf_id}, f)
    session["import_token"] = token
    conn = get_db()
    try:
        plan = run_import(conn, rows, shelf_id, set())
    finally:
        conn.rollback()
        conn.close()
    shelf = next((s for s in get_shelves() if s["id"] == shelf_id), None)
    return render_template("import_preview.html", plan=plan, skipped=skipped, fmt=FORMAT_NAMES[fmt],
                           filename=file.filename, shelf=shelf, statuses=STATUSES)

@app.route("/import_csv/confirm", methods=["POST"])
def import_csv_confirm():
    token = session.pop("import_token", None)
    path = _import_file(token) if token and re.fullmatch(r"[\w-]+", token) else None
    if not path or not os.path.exists(path):
        flash("That import expired. Choose the file again.", "warning")
        return redirect(url_for("index"))
    with open(path) as f:
        data = json.load(f)
    os.unlink(path)
    separate = {int(i) for i in request.form.getlist("separate") if i.isdigit()}
    conn = get_db()
    result = run_import(conn, data["rows"], data["shelf_id"], separate)
    conn.commit()
    need_cover = [b for b in result["new"] if not b["cover_url"]]
    covers = _fetch_import_covers(need_cover)
    conn.executemany("UPDATE books SET cover_url = ? WHERE id = ?", [(u, i) for i, u in covers.items()])
    conn.commit()
    conn.close()
    n, e = len(result["new"]), len(result["existing"]) + len(result["unsure"]) - len(separate & {u["i"] for u in result["unsure"]})
    flash(f"Imported {n} new book{'s' if n != 1 else ''}; {e} already in your library got any missing details filled in.", "success")
    return redirect(url_for("index", shelf=data["shelf_id"]))

@app.route("/add_tag/<int:book_id>", methods=["POST"])
def add_tag(book_id: int):
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    tag_name = request.form.get("tag_name", "").strip()
    color = request.form.get("color", "gray").strip()
    if color not in TAG_COLORS:
        color = "gray"
    
    if not tag_name:
        flash("Tag name cannot be empty.", "warning")
        return redirect(url_for("index", shelf=shelf_id))
    
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute("INSERT INTO book_tags (book_id, tag_name, color) VALUES (?, ?, ?)", (book_id, tag_name, color))
        conn.commit()
        flash(f"Tag '{tag_name}' added.", "success")
    except sqlite3.IntegrityError:
        flash("Tag already exists for this book.", "warning")
    finally:
        conn.close()
    
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/remove_tag/<int:book_id>/<tag_name>", methods=["POST"])
def remove_tag(book_id: int, tag_name: str):
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM book_tags WHERE book_id = ? AND tag_name = ?", (book_id, tag_name))
    conn.commit()
    conn.close()
    
    flash(f"Tag '{tag_name}' removed.", "success")
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/delete_tag/<tag_name>", methods=["POST"])
def delete_tag(tag_name: str):
    """Permanently delete a tag from the entire library"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    return_to = request.form.get("return_to", "index")
    
    conn = get_db()
    cur = conn.cursor()
    # Delete all instances of this tag from all books
    cur.execute("DELETE FROM book_tags WHERE tag_name = ?", (tag_name,))
    conn.commit()
    conn.close()
    
    flash(f"Tag '{tag_name}' deleted from library.", "success")
    if return_to == "manage_tags":
        return redirect(url_for("manage_tags", shelf=shelf_id))
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/manage_tags", methods=["GET"])
def manage_tags():
    """Tag management page"""
    shelf_id = request.args.get("shelf", type=int) or get_default_shelf_id()
    
    conn = get_db()
    cur = conn.cursor()
    
    # Get active shelf
    cur.execute("SELECT * FROM shelves WHERE id = ?", (shelf_id,))
    active_shelf = cur.fetchone()
    
    # Get all unique tags with their colors and usage counts
    cur.execute("""
        SELECT tag_name, color, COUNT(DISTINCT book_id) as book_count
        FROM book_tags
        GROUP BY tag_name, color
        ORDER BY tag_name
    """)
    tags_data = cur.fetchall()
    
    conn.close()
    
    shelves = get_shelves()
    return render_template(
        "manage_tags.html",
        tags_data=tags_data,
        shelves=shelves,
        active_shelf=active_shelf
    )

@app.route("/update_all_tag_color/<tag_name>", methods=["POST"])
def update_all_tag_color(tag_name: str):
    """Update color for all instances of a tag"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    color = request.form.get("color", "gray").strip()
    if color not in TAG_COLORS:
        color = "gray"
    
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE book_tags SET color = ? WHERE tag_name = ?", (color, tag_name))
    conn.commit()
    conn.close()
    
    flash(f"Updated color for all '{tag_name}' tags.", "success")
    return redirect(url_for("manage_tags", shelf=shelf_id))

@app.route("/update_tag_color/<int:book_id>/<tag_name>", methods=["POST"])
def update_tag_color(book_id: int, tag_name: str):
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    color = request.form.get("color", "gray").strip()
    if color not in TAG_COLORS:
        color = "gray"
    
    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE book_tags SET color = ? WHERE book_id = ? AND tag_name = ?", (color, book_id, tag_name))
    conn.commit()
    conn.close()
    
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/fetch_covers", methods=["POST"])
def fetch_covers():
    """Fetch covers for all books that don't have them"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    
    conn = get_db()
    cur = conn.cursor()
    
    if request.form.get("rematch"):
        # Everything except uploaded covers
        cur.execute("SELECT id, title, author FROM books WHERE cover_url IS NULL OR cover_url NOT LIKE '/static/%'")
    else:
        cur.execute("SELECT id, title, author FROM books WHERE cover_url IS NULL OR cover_url = ''")
    books_without_covers = cur.fetchall()
    conn.close()
    
    covers = fetch_covers_parallel([(b[0], b[1], b[2]) for b in books_without_covers])
    conn = get_db()
    conn.executemany("UPDATE books SET cover_url = ? WHERE id = ?", [(url, bid) for bid, url in covers.items()])
    conn.commit()
    conn.close()
    updated_count = len(covers)
    
    if updated_count > 0:
        flash(f"Updated {updated_count} book{'s' if updated_count != 1 else ''} with cover images.", "success")
    else:
        flash("No new covers found. Books without an exact title match keep their current cover.", "info")
    
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/upload_cover/<int:book_id>", methods=["POST"])
def upload_cover(book_id: int):
    """Upload a custom cover image for a book"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    back = f"/book/{book_id}" if request.form.get("return_to") == "book" else url_for("index", shelf=shelf_id)
    
    # Check if file was uploaded
    if 'cover_file' not in request.files:
        flash("No file uploaded.", "danger")
        return redirect(back)
    
    file = request.files['cover_file']
    
    # Check if file was selected
    if file.filename == '':
        flash("No file selected.", "danger")
        return redirect(back)
    
    # Validate file type
    if file and allowed_file(file.filename):
        # Create secure filename with book_id to avoid conflicts
        ext = file.filename.rsplit('.', 1)[1].lower()
        filename = f"book_{book_id}.{ext}"
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        
        # Save file
        file.save(filepath)
        
        # Update database with new cover URL
        cover_url = f"/static/uploads/{filename}"
        conn = get_db()
        cur = conn.cursor()
        cur.execute("UPDATE books SET cover_url = ? WHERE id = ?", (cover_url, book_id))
        conn.commit()
        conn.close()
        
        flash("Custom cover uploaded successfully!", "success")
    else:
        flash("Invalid file type. Please upload an image (PNG, JPG, JPEG, GIF, or WebP).", "danger")
    
    return redirect(back)

@app.route("/switch_edition/<int:book_id>", methods=["POST"])
def switch_edition(book_id: int):
    """Switch a book to a different edition (US, GB, etc.) by fetching new data"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    new_edition = request.form.get("edition", "US").strip()
    
    conn = get_db()
    cur = conn.cursor()
    
    # Get current book data
    cur.execute("SELECT title, author, isbn, edition FROM books WHERE id = ?", (book_id,))
    book = cur.fetchone()
    
    if not book:
        flash("Book not found.", "danger")
        conn.close()
        return redirect(url_for("index", shelf=shelf_id))
    
    title, author, current_isbn, current_edition = book[0], book[1], book[2], book[3]
    
    # If already on this edition, just refresh
    if current_edition == new_edition:
        flash(f"Already on {new_edition} edition. Refreshing data...", "info")
    
    # Always search for the book in the specified edition to get fresh data
    items = google_books(f"{title} {author}", new_edition, max_results=5)
    if items:
        # Use the first result
        parsed = items[0]
        new_cover = parsed.get("cover_url", "")
        new_genre = parsed.get("genre", "Unknown")
        new_isbn = parsed.get("isbn", "")

        try:
            cur.execute("""
                UPDATE books
                SET cover_url = ?, genre = ?, isbn = ?, edition = ?
                WHERE id = ?
            """, (new_cover, new_genre, new_isbn, new_edition, book_id))
            conn.commit()
            if new_cover:
                flash(f"Switched to {new_edition} edition with updated cover and details.", "success")
            else:
                flash(f"Switched to {new_edition} edition (no cover found).", "success")
        except sqlite3.IntegrityError:
            flash(f"That {new_edition} edition is already in your library as another book.", "warning")
    else:
        flash(f"No {new_edition} edition found (or the Google Books quota is used up).", "warning")

    conn.close()
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/rename_library", methods=["POST"])
def rename_library():
    name = request.form.get("library_name", "").strip()[:60]
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    if not name:
        flash("Library name can't be empty.", "warning")
        return redirect(url_for("index", shelf=shelf_id))
    set_setting("library_name", name)
    flash(f"Library renamed to \"{name}\".", "success")
    return redirect(url_for("index", shelf=shelf_id))

# --------------- admin ----------------
@app.route("/admin", methods=["GET"])
def admin():
    conn = get_db()
    stats = {
        "books": conn.execute("SELECT COUNT(*) FROM books").fetchone()[0],
        "shelves": conn.execute("SELECT COUNT(*) FROM shelves").fetchone()[0],
        "tags": conn.execute("SELECT COUNT(DISTINCT tag_name) FROM book_tags").fetchone()[0],
    }
    conn.close()
    return render_template(
        "admin.html",
        stats=stats,
        has_app_password=bool(app_password_hash()),
        has_admin_password=bool(admin_password_hash()),
        public_view=public_view(),
        has_google_key=bool(google_api_key()),
        local=is_local_request(),
        db_path=DB_PATH,
        backup_dir=BACKUP_DIR,
    )

@app.route("/admin/settings", methods=["POST"])
def admin_settings():
    action = request.form.get("action")
    if action == "name":
        name = request.form.get("library_name", "").strip()[:60]
        if name:
            set_setting("library_name", name)
            flash("Library name saved.", "success")
    elif action == "app_password":
        pw = request.form.get("password", "")
        if request.form.get("remove"):
            set_setting("app_password_hash", "")
            flash("Password removed. Anyone who can reach the library can now edit it.", "warning")
        elif len(pw) >= 8:
            set_setting("app_password_hash", generate_password_hash(pw))
            flash("Library password saved. Other devices need to log in again.", "success")
        else:
            flash("Passwords need at least 8 characters.", "danger")
    elif action == "admin_password":
        pw = request.form.get("password", "")
        if len(pw) >= 8:
            set_setting("admin_password_hash", generate_password_hash(pw))
            if session.get("role") == "admin":
                start_session("admin")
            flash("Admin password saved. Other devices need to log in again.", "success")
        else:
            flash("Passwords need at least 8 characters.", "danger")
    elif action == "logout_all":
        set_setting("session_epoch", str(int(get_setting("session_epoch", "0")) + 1))
        if session.get("role") == "admin":
            start_session("admin")
        flash("Logged out every other device.", "success")
    elif action == "public_view":
        set_setting("public_view", "yes" if request.form.get("public_view") else "no")
        flash("Visitor setting saved.", "success")
    elif action == "google_key":
        set_setting("google_books_api_key", request.form.get("google_key", "").strip())
        flash("Google Books key saved.", "success")
    return redirect(url_for("admin"))

@app.route("/admin/backup", methods=["GET"])
def admin_backup():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "library.db")
        snapshot_db(path)
        with open(path, "rb") as f:
            data = io.BytesIO(f.read())
    return send_file(data, as_attachment=True, download_name=f"library-{date.today().isoformat()}.db",
                     mimetype="application/vnd.sqlite3")

@app.route("/admin/backup.zip", methods=["GET"])
def admin_backup_zip():
    data = io.BytesIO()
    write_backup_zip(data)
    data.seek(0)
    return send_file(data, as_attachment=True, download_name=f"library-{date.today().isoformat()}.zip",
                     mimetype="application/zip")

@app.route("/admin/export.csv", methods=["GET"])
def admin_export_csv():
    conn = get_db()
    books = export_books(conn)
    conn.close()
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(CSV_EXPORT_COLUMNS)
    for b in books:
        isbn = b["isbn"] or ""
        w.writerow([_csv_safe(v) for v in (
            b["title"], b["author"], isbn if len(isbn) == 10 else "", isbn if len(isbn) == 13 else "",
            EXPORT_SHELF[b["status"] or "unread"], ", ".join(t["name"] for t in b["tags"]),
            (b["added_date"] or "")[:10].replace("-", "/"), (b["finished_date"] or "").replace("-", "/"),
            b["genre"], "; ".join(b["shelves"]), b["cover_url"],
        )])
    return send_file(io.BytesIO(out.getvalue().encode("utf-8-sig")), as_attachment=True,
                     download_name=f"library-{date.today().isoformat()}.csv", mimetype="text/csv")

@app.route("/admin/export.json", methods=["GET"])
def admin_export_json():
    conn = get_db()
    data = {
        "format": "hauslib", "version": 1, "exported_at": datetime.now().isoformat(timespec="seconds"),
        "library_name": get_library_name(),
        "shelves": [r[0] for r in conn.execute("SELECT name FROM shelves ORDER BY name")],
        "books": export_books(conn),
    }
    conn.close()
    return send_file(io.BytesIO(json.dumps(data, indent=2, ensure_ascii=False).encode()), as_attachment=True,
                     download_name=f"library-{date.today().isoformat()}.json", mimetype="application/json")

# --------------- export / backup ----------------
CSV_EXPORT_COLUMNS = ["Title", "Author", "ISBN", "ISBN13", "Exclusive Shelf", "Bookshelves", "Date Added",
                      "Date Read", "Genre", "Lists", "Cover URL"]
EXPORT_SHELF = {"read": "read", "to_read": "to-read", "unread": ""}
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "backups")

def _csv_safe(v) -> str:
    # Spreadsheet apps run cells starting with these as formulas
    v = "" if v is None else str(v)
    return "'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v

def export_books(conn) -> list[dict]:
    shelves, tags = {}, {}
    for r in conn.execute("SELECT si.book_id, s.name FROM shelf_items si JOIN shelves s ON s.id = si.shelf_id ORDER BY s.name"):
        shelves.setdefault(r[0], []).append(r[1])
    for r in conn.execute("SELECT book_id, tag_name, color FROM book_tags ORDER BY tag_name"):
        tags.setdefault(r[0], []).append({"name": r[1], "color": r[2]})
    loans = {}
    for r in conn.execute("SELECT * FROM loans ORDER BY lent_date, id"):
        loans.setdefault(r["book_id"], []).append({k: r[k] for k in ("borrower", "lent_date", "due_date", "returned_date", "note")})
    books = [dict(r) for r in conn.execute("SELECT * FROM books ORDER BY id")]
    for b in books:
        b["shelves"], b["tags"], b["loans"] = shelves.get(b["id"], []), tags.get(b["id"], []), loans.get(b["id"], [])
    return books

def snapshot_db(dest: str):
    src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(dest)
    src.backup(dst)
    # A single self-contained file, not one that needs -wal/-shm beside it
    dst.execute("PRAGMA journal_mode = DELETE")
    src.close()
    dst.close()

def write_backup_zip(fileobj):
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "library.db")
        snapshot_db(db)
        with zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.write(db, "library.db")
            for name in sorted(os.listdir(UPLOAD_FOLDER)):
                path = os.path.join(UPLOAD_FOLDER, name)
                if os.path.isfile(path) and allowed_file(name):
                    zf.write(path, f"uploads/{name}")

def daily_backup(keep: int = 14) -> str | None:
    """Today's full backup in BACKUP_DIR (if not made yet), keeping the newest `keep`."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, f"library-{date.today().isoformat()}.zip")
    made = None
    if not os.path.exists(path):
        with open(path + ".part", "wb") as f:
            write_backup_zip(f)
        os.replace(path + ".part", path)
        made = path
    for old in sorted(glob.glob(os.path.join(BACKUP_DIR, "library-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].zip")))[:-max(keep, 1)]:
        os.unlink(old)
    return made

def restore_backup(src: str) -> str:
    """Replace the library with a .zip or .db backup. Returns where the old library was saved."""
    with tempfile.TemporaryDirectory() as tmp:
        db, uploads = os.path.join(tmp, "library.db"), []
        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as zf:
                if "library.db" not in zf.namelist():
                    raise ValueError("No library.db in that zip.")
                with open(db, "wb") as f:
                    f.write(zf.read("library.db"))
                for name in zf.namelist():
                    base = name[len("uploads/"):] if name.startswith("uploads/") else ""
                    if base and base == secure_filename(base) and allowed_file(base):
                        uploads.append((base, zf.read(name)))
        else:
            with open(src, "rb") as s, open(db, "wb") as d:
                d.write(s.read())
        try:
            check = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            ok = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            tables = {r[0] for r in check.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            check.close()
        except sqlite3.DatabaseError:
            ok, tables = False, set()
        if not ok or not {"books", "shelves", "shelf_items"} <= tables:
            raise ValueError("That isn't a hauslib library backup.")
        os.makedirs(BACKUP_DIR, exist_ok=True)
        saved = os.path.join(BACKUP_DIR, f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S}.db")
        snapshot_db(saved)
        src_conn, dst_conn = sqlite3.connect(db), sqlite3.connect(DB_PATH)
        src_conn.backup(dst_conn)
        src_conn.close()
        dst_conn.close()
        for name, data in uploads:
            with open(os.path.join(UPLOAD_FOLDER, name), "wb") as f:
                f.write(data)
    ensure_schema()
    return saved

# --------------- barcode scanning ----------------
@app.route("/lookup_isbn", methods=["GET"])
def lookup_isbn_route():
    isbn = normalize_isbn(request.args.get("isbn", ""))
    if not isbn:
        return jsonify({"error": "That barcode isn't an ISBN. Book barcodes start with 978 or 979."}), 400

    candidates = {isbn, isbn10_to_13(isbn) if len(isbn) == 10 else isbn}
    conn = get_db()
    placeholders = ",".join("?" * len(candidates))
    row = conn.execute(f"SELECT * FROM books WHERE isbn IN ({placeholders})", tuple(candidates)).fetchone()
    if row:
        owned = owned_summary(conn, row)
        conn.close()
        return jsonify({"book": owned, "owned": owned, "match": "isbn"})
    conn.close()

    book = lookup_isbn(isbn)
    if not book:
        return jsonify({"error": f"No book found for ISBN {isbn}. Try searching by title instead.",
                        "isbn": isbn10_to_13(isbn) if len(isbn) == 10 else isbn}), 404
    conn = get_db()
    row, sure = find_owned_book(conn, book["title"], book["author"])
    owned = owned_summary(conn, row) if row else None
    conn.close()
    return jsonify({"book": book, "owned": owned, "match": ("title" if sure else "maybe") if row else None})

def owned_summary(conn, row) -> dict:
    shelves = [r[0] for r in conn.execute(
        "SELECT s.name FROM shelf_items si JOIN shelves s ON s.id = si.shelf_id WHERE si.book_id = ? ORDER BY s.name",
        (row["id"],))]
    loan = open_loan(conn, row["id"])
    return {"id": row["id"], "isbn": row["isbn"] or "", "title": row["title"], "author": row["author"],
            "genre": row["genre"], "cover_url": row["cover_url"] or "", "shelves": ", ".join(shelves),
            "loan": {"borrower": loan["borrower"], "lent_date": loan["lent_date"],
                     "age": loan_age(loan["lent_date"])} if loan else None}

EDITIONS = ("US", "GB", "CA", "AU")

def valid_date(value: str | None) -> str | None:
    try:
        return datetime.strptime((value or "").strip(), "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None

def book_context(conn, book_id: int) -> dict | None:
    book = conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if not book:
        return None
    return {
        "book": book,
        "tags": conn.execute("SELECT tag_name, color FROM book_tags WHERE book_id = ? ORDER BY tag_name", (book_id,)).fetchall(),
        "book_shelves": {r[0] for r in conn.execute("SELECT shelf_id FROM shelf_items WHERE book_id = ?", (book_id,))},
        "library_tags": conn.execute("SELECT tag_name, MIN(color) FROM book_tags GROUP BY tag_name ORDER BY tag_name").fetchall(),
        "shelves": conn.execute("SELECT * FROM shelves ORDER BY name").fetchall(),
        "statuses": STATUSES,
        "editions": EDITIONS,
        "today": date.today().isoformat(),
        **loan_context(conn, book_id),
    }

def loan_context(conn, book_id: int) -> dict:
    loans = conn.execute("SELECT * FROM loans WHERE book_id = ? ORDER BY lent_date DESC, id DESC", (book_id,)).fetchall()
    return {
        "book_id": book_id,
        "loan": next((l for l in loans if not l["returned_date"]), None),
        "past_loans": [l for l in loans if l["returned_date"]],
        "borrowers": [r[0] for r in conn.execute(
            "SELECT borrower FROM loans GROUP BY borrower COLLATE NOCASE ORDER BY MAX(lent_date) DESC LIMIT 50")],
        "today": date.today().isoformat(),
    }

def open_loan(conn, book_id: int):
    return conn.execute("SELECT * FROM loans WHERE book_id = ? AND returned_date IS NULL", (book_id,)).fetchone()

def loan_age(since: str | None) -> str:
    try:
        days = (date.today() - date.fromisoformat(since)).days
    except (TypeError, ValueError):
        return ""
    if days < 1:
        return "today"
    for size, unit in ((365, "year"), (30, "month"), (7, "week"), (1, "day")):
        if days >= size:
            n = days // size
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return ""

app.jinja_env.filters["loan_age"] = loan_age

def loan_panel(conn, book_id: int) -> str:
    return render_template("_loan.html", **loan_context(conn, book_id))

@app.route("/api/book/<int:book_id>/lend", methods=["POST"])
def api_book_lend(book_id: int):
    f = request.form
    borrower = " ".join(f.get("borrower", "").split())[:100]
    if not borrower:
        return jsonify({"error": "Who's borrowing it?"}), 400
    lent = valid_date(f.get("lent_date")) or date.today().isoformat()
    due = valid_date(f.get("due_date"))
    if due and due < lent:
        return jsonify({"error": "The due date is before the lent date."}), 400
    conn = get_db()
    if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Book not found."}), 404
    try:
        conn.execute("INSERT INTO loans (book_id, borrower, lent_date, due_date, note) VALUES (?, ?, ?, ?, ?)",
                     (book_id, borrower, lent, due, f.get("note", "").strip()[:500] or None))
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "That book is already lent out."}), 409
    conn.commit()
    html = loan_panel(conn, book_id)
    conn.close()
    return jsonify({"ok": True, "html": html})

@app.route("/api/book/<int:book_id>/return", methods=["POST"])
def api_book_return(book_id: int):
    conn = get_db()
    loan = open_loan(conn, book_id)
    if not loan:
        conn.close()
        return jsonify({"error": "That book isn't lent out."}), 404
    returned = valid_date(request.form.get("returned_date")) or date.today().isoformat()
    conn.execute("UPDATE loans SET returned_date = ? WHERE id = ?", (max(returned, loan["lent_date"]), loan["id"]))
    conn.commit()
    html = loan_panel(conn, book_id)
    conn.close()
    return jsonify({"ok": True, "html": html, "borrower": loan["borrower"]})

@app.route("/api/loan/<int:loan_id>/delete", methods=["POST"])
def api_loan_delete(loan_id: int):
    conn = get_db()
    row = conn.execute("SELECT book_id FROM loans WHERE id = ?", (loan_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "Not found."}), 404
    conn.execute("DELETE FROM loans WHERE id = ?", (loan_id,))
    conn.commit()
    html = loan_panel(conn, row[0])
    conn.close()
    return jsonify({"ok": True, "html": html})

@app.route("/book/<int:book_id>", methods=["GET"])
def book_page(book_id: int):
    conn = get_db()
    ctx = book_context(conn, book_id)
    conn.close()
    if not ctx:
        flash("Book not found.", "warning")
        return redirect(url_for("index"))
    return render_template("book.html", **ctx, active_shelf=None)

@app.route("/api/book/<int:book_id>/panel", methods=["GET"])
def api_book_panel(book_id: int):
    conn = get_db()
    ctx = book_context(conn, book_id)
    conn.close()
    if not ctx:
        return jsonify({"error": "Book not found."}), 404
    return render_template("_book_details.html", **ctx, compact=True,
                           just_added=request.args.get("added", type=int))

@app.route("/book/<int:book_id>", methods=["POST"])
def api_book_save(book_id: int):
    f = request.form
    title, author = f.get("title", "").strip(), f.get("author", "").strip()
    if not (title and author):
        return jsonify({"error": "Title and author are required."}), 400
    status = f.get("status", "unread")
    if status not in STATUSES:
        status = "unread"
    isbn = normalize_isbn(f.get("isbn", ""))
    if isbn and len(isbn) == 10:
        isbn = isbn10_to_13(isbn)
    fields = {
        "title": title[:300],
        "author": author[:300],
        "genre": f.get("genre", "").strip()[:200] or None,
        "isbn": isbn,
        "edition": f.get("edition") if f.get("edition") in EDITIONS else "US",
        "release_date": valid_date(f.get("release_date")),
    }
    cover_url = f.get("cover_url")
    if cover_url is not None:
        cover_url = cover_url.strip()
        if cover_url.startswith(("https://", "http://", "/static/uploads/")):
            fields["cover_url"] = cover_url
    conn = get_db()
    if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Book not found."}), 404
    try:
        conn.execute(f"UPDATE books SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                     (*fields.values(), book_id))
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "Another book already has that ISBN."}), 409
    set_status(conn, book_id, status, valid_date(f.get("finished_date")))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "title": title})

def tags_json(conn, book_id: int) -> list[dict]:
    return [{"name": r[0], "color": r[1]} for r in
            conn.execute("SELECT tag_name, color FROM book_tags WHERE book_id = ? ORDER BY tag_name", (book_id,))]

@app.route("/api/book/<int:book_id>/tags", methods=["POST"])
def api_book_tags(book_id: int):
    name = request.form.get("tag_name", "").strip()[:60]
    if not name:
        return jsonify({"error": "Tag name can't be empty."}), 400
    conn = get_db()
    if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Book not found."}), 404
    if request.form.get("action") == "remove":
        conn.execute("DELETE FROM book_tags WHERE book_id = ? AND tag_name = ?", (book_id, name))
    else:
        existing = conn.execute("SELECT color FROM book_tags WHERE tag_name = ? LIMIT 1", (name,)).fetchone()
        color = request.form.get("color", "")
        color = existing[0] if existing else (color if color in TAG_COLORS else "gray")
        conn.execute("INSERT OR IGNORE INTO book_tags (book_id, tag_name, color) VALUES (?, ?, ?)", (book_id, name, color))
    conn.commit()
    tags = tags_json(conn, book_id)
    conn.close()
    return jsonify({"ok": True, "tags": tags})

@app.route("/api/book/<int:book_id>/shelf", methods=["POST"])
def api_book_shelf(book_id: int):
    shelf_id = request.form.get("shelf_id", type=int)
    conn = get_db()
    if not conn.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone() or \
            not conn.execute("SELECT 1 FROM shelves WHERE id = ?", (shelf_id,)).fetchone():
        conn.close()
        return jsonify({"error": "Not found."}), 404
    if request.form.get("on") == "1":
        conn.execute("INSERT OR IGNORE INTO shelf_items(shelf_id, book_id) VALUES (?, ?)", (shelf_id, book_id))
    else:
        conn.execute("DELETE FROM shelf_items WHERE shelf_id = ? AND book_id = ?", (shelf_id, book_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})

@app.route("/api/book/<int:book_id>/remove", methods=["POST"])
def api_book_remove(book_id: int):
    # Undo for a scan: take it off the shelf, and drop the book if it's on no shelf at all
    shelf_id = request.form.get("shelf_id", type=int)
    conn = get_db()
    conn.execute("DELETE FROM shelf_items WHERE shelf_id = ? AND book_id = ?", (shelf_id, book_id))
    deleted = False
    if not conn.execute("SELECT 1 FROM shelf_items WHERE book_id = ?", (book_id,)).fetchone():
        conn.execute("DELETE FROM book_tags WHERE book_id = ?", (book_id,))
        deleted = conn.execute("DELETE FROM books WHERE id = ?", (book_id,)).rowcount > 0
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "deleted": deleted})

def set_status(conn, book_id: int, status: str, finished: str | None = None):
    if status != "read":
        finished = None
    elif not finished:
        row = conn.execute("SELECT finished_date FROM books WHERE id = ?", (book_id,)).fetchone()
        finished = (row and row[0]) or date.today().isoformat()
    conn.execute("UPDATE books SET status = ?, finished_date = ? WHERE id = ?", (status, finished, book_id))

@app.route("/api/book/<int:book_id>/status", methods=["POST"])
def api_book_status(book_id: int):
    status = request.form.get("status", "")
    if status not in STATUSES:
        return jsonify({"error": "Unknown status."}), 400
    conn = get_db()
    set_status(conn, book_id, status)
    conn.commit()
    row = conn.execute("SELECT status, finished_date FROM books WHERE id = ?", (book_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"error": "Book not found."}), 404
    return jsonify({"ok": True, "status": row[0], "finished_date": row[1]})

@app.route("/api/book/<int:book_id>/isbn", methods=["POST"])
def api_book_isbn(book_id: int):
    isbn = normalize_isbn(request.form.get("isbn", ""))
    if isbn and len(isbn) == 10:
        isbn = isbn10_to_13(isbn)
    conn = get_db()
    saved = backfill_isbn(conn, book_id, isbn)
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "saved": saved})

@app.route("/api/add", methods=["POST"])
def api_add():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    isbn = request.form.get("isbn")
    title = request.form.get("title")
    author = request.form.get("author")
    if not (title and author):
        return jsonify({"error": "Missing book data."}), 400
    book_id, already = add_book_to_shelf(
        shelf_id, isbn, title, author,
        request.form.get("genre"), request.form.get("cover_url") or "",
        request.form.get("edition", "US"),
        added_via=request.form.get("added_via", "scan"),
        force_new=request.form.get("force_new") == "1",
    )
    return jsonify({"ok": True, "already": already, "title": title, "id": book_id})

def admin_cli(argv: list[str]) -> int:
    import getpass
    usage = """usage: python app.py admin <command>
  set-admin-password      set the admin password (for /admin from other devices)
  set-password            set the library password (needed to edit)
  remove-password         remove the library password (anyone on the network can edit)
  logout-all              log out every device (passwords stay the same)
  public-view yes|no      let visitors browse without logging in
  set-name "Name"         rename the library
  status                  show current settings
  backup [--keep N]       save today's full backup (.zip) to backups/, keep the newest N (default 14)
  restore <file> [--yes]  replace the library with a .zip or .db backup
  hash-password           read a password on stdin, print its hash (used by setup scripts)"""
    if not argv:
        print(usage)
        return 1
    cmd, args = argv[0], argv[1:]
    def ask_password() -> str | None:
        pw = getpass.getpass("New password (8+ characters): ")
        if len(pw) < 8:
            print("Too short.")
            return None
        if getpass.getpass("Again: ") != pw:
            print("Didn't match.")
            return None
        return pw
    if cmd == "hash-password":
        import sys
        print(generate_password_hash(sys.stdin.readline().rstrip("\n")))
    elif cmd in ("set-admin-password", "set-password"):
        pw = ask_password()
        if not pw:
            return 1
        set_setting("admin_password_hash" if cmd == "set-admin-password" else "app_password_hash", generate_password_hash(pw))
        print("Saved.")
    elif cmd == "remove-password":
        set_setting("app_password_hash", "")
        print("Library password removed.")
    elif cmd == "logout-all":
        set_setting("session_epoch", str(int(get_setting("session_epoch", "0")) + 1))
        print("Every device is logged out.")
    elif cmd == "public-view" and args and args[0] in ("yes", "no"):
        set_setting("public_view", args[0])
        print(f"Public view: {args[0]}")
    elif cmd == "set-name" and args:
        set_setting("library_name", " ".join(args)[:60])
        print(f"Library name: {get_library_name()}")
    elif cmd == "status":
        print(f"Library name:      {get_library_name()}")
        print(f"Database:          {DB_PATH}")
        print(f"Library password:  {'set' if app_password_hash() else 'none (anyone on the network can edit)'}")
        print(f"Admin password:    {'set' if admin_password_hash() else 'none (/admin only works on this machine)'}")
        print(f"Visitors browse:   {'yes' if public_view() else 'no'}")
        print(f"Google Books key:  {'set' if google_api_key() else 'none (using Open Library)'}")
    elif cmd == "backup":
        nxt = args[args.index("--keep") + 1:][:1] if "--keep" in args else []
        made = daily_backup(int(nxt[0]) if nxt and nxt[0].isdigit() else 14)
        if made:
            print(f"==> Backed up to {made}")
    elif cmd == "restore" and args and not args[0].startswith("-"):
        if not os.path.isfile(args[0]):
            print(f"No such file: {args[0]}")
            return 1
        if "--yes" not in args and input(f"Replace the library at {DB_PATH} with {args[0]}? [y/N] ").lower() not in ("y", "yes"):
            return 1
        try:
            saved = restore_backup(args[0])
        except ValueError as e:
            print(e)
            return 1
        print(f"Restored. The previous library was saved to {saved}")
    else:
        print(usage)
        return 1
    return 0

ensure_schema()

if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "admin":
        raise SystemExit(admin_cli(sys.argv[2:]))
    # Debug (Werkzeug debugger) only on localhost
    debug = os.getenv("FLASK_DEBUG") == "1"
    host = "127.0.0.1" if debug else os.getenv("HOST", "0.0.0.0")
    app.run(debug=debug, host=host, port=int(os.getenv("PORT", "8080")))
