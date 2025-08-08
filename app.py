import sqlite3
import requests
from flask import Flask, render_template, request, redirect, url_for, flash

app = Flask(__name__)
app.secret_key = "dev"  # for flash msgs

# ---- YOUR GOOGLE BOOKS API KEY ----
GOOGLE_BOOKS_API_KEY = ""

# ---- DB helpers ----
def get_db():
    conn = sqlite3.connect("library.db")
    conn.row_factory = sqlite3.Row
    return conn

def ensure_schema():
    conn = get_db()
    cur = conn.cursor()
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
    conn.commit()
    conn.close()

ensure_schema()

# ---- utils ----
def best_cover(url: str | None) -> str:
    """Try to upgrade Google Books thumbnail to a larger image."""
    if not url:
        return ""
    # normalize to https
    u = url.replace("http://", "https://")
    # Common patterns to bump quality
    u = u.replace("zoom=1", "zoom=2")
    u = u.replace("&edge=curl", "")
    # Some links have `&img=1`; keep it but zoom up
    return u

def parse_gbook_item(item):
    vi = item.get("volumeInfo", {})
    image = (vi.get("imageLinks") or {}).get("thumbnail") or (vi.get("imageLinks") or {}).get("smallThumbnail")
    authors = vi.get("authors") or []
    cats = vi.get("categories") or []
    # Prefer real ISBN if present
    isbn = None
    for ident in vi.get("industryIdentifiers", []):
        if ident.get("type") in ("ISBN_13", "ISBN_10"):
            isbn = ident.get("identifier")
            break
    if not isbn:
        # Fallback to Google volume id (still store; UNIQUE prevents dups)
        isbn = item.get("id")

    return {
        "isbn": isbn,
        "title": vi.get("title", "Untitled"),
        "author": ", ".join(authors) if authors else "Unknown Author",
        "genre": ", ".join(cats) if cats else "Unknown",
        "cover_url": best_cover(image),
    }

# ---- routes ----
@app.route("/", methods=["GET"])
def index():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM books ORDER BY id DESC")
    books = cur.fetchall()
    conn.close()
    return render_template("index.html", books=books, results=[])

@app.route("/search", methods=["POST"])
def search():
    query = request.form.get("query", "").strip()
    results = []
    if query:
        url = f"https://www.googleapis.com/books/v1/volumes?q={requests.utils.quote(query)}&printType=books&maxResults=12&key={GOOGLE_BOOKS_API_KEY}"
        try:
            r = requests.get(url, timeout=10)
            data = r.json() if r.ok else {}
            for item in data.get("items", []):
                results.append(parse_gbook_item(item))
        except Exception as e:
            flash("Search failed. Try again.", "danger")

    # also show current library
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT * FROM books ORDER BY id DESC")
    books = cur.fetchall()
    conn.close()
    return render_template("index.html", books=books, results=results, query=query)

@app.route("/add", methods=["POST"])
def add():
    """Add a book from hidden inputs (posted from a search card)."""
    isbn = request.form.get("isbn")
    title = request.form.get("title")
    author = request.form.get("author")
    genre = request.form.get("genre")
    cover_url = request.form.get("cover_url") or ""

    if not (isbn and title and author):
        flash("Missing book data.", "warning")
        return redirect(url_for("index"))

    conn = get_db()
    cur = conn.cursor()

    # Deduplicate by ISBN
    cur.execute("SELECT id FROM books WHERE isbn = ?", (isbn,))
    if cur.fetchone():
        conn.close()
        flash("That book is already in your library.", "info")
        return redirect(url_for("index"))

    cur.execute(
        "INSERT INTO books (title, author, genre, status, cover_url, isbn) VALUES (?, ?, ?, 'unread', ?, ?)",
        (title, author, genre, cover_url, isbn),
    )
    conn.commit()
    conn.close()
    flash("Book added!", "success")
    return redirect(url_for("index"))

@app.route("/delete/<int:book_id>", methods=["POST"])
def delete(book_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM books WHERE id = ?", (book_id,))
    conn.commit()
    conn.close()
    flash("Book deleted.", "success")
    return redirect(url_for("index"))

if __name__ == "__main__":
    app.run(debug=True)
