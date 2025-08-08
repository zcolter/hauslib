import os
import sqlite3
import requests
from flask import Flask, render_template, request, redirect, url_for, flash
from dotenv import load_dotenv

# Load .env (GOOGLE_BOOKS_API_KEY, etc.)
load_dotenv()

app = Flask(__name__)
app.secret_key = "dev"  # unchanged

# ---- API key from env ----
GOOGLE_BOOKS_API_KEY = os.getenv("GOOGLE_BOOKS_API_KEY", "")
if not GOOGLE_BOOKS_API_KEY:
    print("[WARN] GOOGLE_BOOKS_API_KEY is not set; API search may fail.")

# ---------------- DB helpers ----------------
def get_db():
    conn = sqlite3.connect("library.db")
    conn.row_factory = sqlite3.Row
    return conn

def ensure_schema():
    conn = get_db()
    cur = conn.cursor()

    # Canonical books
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

    # Shelves
    cur.execute("""
    CREATE TABLE IF NOT EXISTS shelves (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE
    )
    """)

    # Link table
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

    # Ensure defaults
    cur.execute("INSERT OR IGNORE INTO shelves(name) VALUES ('Library')")
    cur.execute("INSERT OR IGNORE INTO shelves(name) VALUES ('Wishlist')")

    # Link any existing books to Library if not already
    cur.execute("SELECT id FROM shelves WHERE name='Library'")
    library_id = cur.fetchone()[0]
    cur.execute("""
        INSERT OR IGNORE INTO shelf_items(shelf_id, book_id)
        SELECT ?, b.id FROM books b
        WHERE NOT EXISTS (
            SELECT 1 FROM shelf_items si WHERE si.book_id = b.id AND si.shelf_id = ?
        )
    """, (library_id, library_id))

    conn.commit()
    conn.close()

ensure_schema()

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

    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT * FROM shelves WHERE id = ?", (shelf_id,))
    active_shelf = cur.fetchone()
    if not active_shelf:
        conn.close()
        flash("Shelf not found. Showing Library.", "warning")
        return redirect(url_for("index"))

    cur.execute("""
        SELECT b.* FROM books b
        JOIN shelf_items si ON si.book_id = b.id
        WHERE si.shelf_id = ?
        ORDER BY b.id DESC
    """, (shelf_id,))
    books = cur.fetchall()
    conn.close()

    shelves = get_shelves()
    return render_template("index.html", books=books, results=[], shelves=shelves, active_shelf=active_shelf)

@app.route("/search", methods=["POST"])
def search():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    query = request.form.get("query", "").strip()
    results = []

    if query:
        url = (
            "https://www.googleapis.com/books/v1/volumes"
            f"?q={requests.utils.quote(query)}&printType=books&maxResults=12&key={GOOGLE_BOOKS_API_KEY}"
        )
        try:
            r = requests.get(url, timeout=10)
            data = r.json() if r.ok else {}
            for item in data.get("items", []):
                results.append(parse_gbook_item(item))
        except Exception:
            flash("Search failed. Try again.", "danger")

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

@app.route("/add", methods=["POST"])
def add():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    isbn = request.form.get("isbn")
    title = request.form.get("title")
    author = request.form.get("author")
    genre = request.form.get("genre")
    cover_url = request.form.get("cover_url") or ""

    if not (isbn and title and author):
        flash("Missing book data.", "warning")
        return redirect(url_for("index", shelf=shelf_id))

    conn = get_db()
    cur = conn.cursor()

    # upsert into books
    book_id = None
    if isbn:
        cur.execute("SELECT id FROM books WHERE isbn = ?", (isbn,))
        row = cur.fetchone()
        if row:
            book_id = row[0]
            cur.execute(
                "UPDATE books SET title=?, author=?, genre=?, cover_url=? WHERE id=?",
                (title, author, genre, cover_url or "", book_id),
            )
        else:
            cur.execute(
                "INSERT INTO books (title, author, genre, status, cover_url, isbn) VALUES (?, ?, ?, 'unread', ?, ?)",
                (title, author, genre, cover_url, isbn),
            )
            book_id = cur.lastrowid
    else:
        cur.execute("SELECT id FROM books WHERE title = ? AND author = ?", (title, author))
        row = cur.fetchone()
        if row:
            book_id = row[0]
        else:
            cur.execute(
                "INSERT INTO books (title, author, genre, status, cover_url) VALUES (?, ?, ?, 'unread', ?)",
                (title, author, genre, cover_url),
            )
            book_id = cur.lastrowid

    # link to shelf
    cur.execute("INSERT OR IGNORE INTO shelf_items(shelf_id, book_id) VALUES (?,?)", (shelf_id, book_id))

    conn.commit()
    conn.close()
    flash("Book added to shelf.", "success")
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

if __name__ == "__main__":
    # Dev server
    app.run(debug=True, host="0.0.0.0", port=5000)
