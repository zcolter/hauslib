import os
import sqlite3
import requests
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify
from dotenv import load_dotenv
from werkzeug.utils import secure_filename

# Load .env (GOOGLE_BOOKS_API_KEY, etc.)
load_dotenv()

app = Flask(__name__)
app.secret_key = "dev"

# ---- API key from env ----
GOOGLE_BOOKS_API_KEY = os.getenv("GOOGLE_BOOKS_API_KEY", "")
if not GOOGLE_BOOKS_API_KEY:
    print("[WARN] GOOGLE_BOOKS_API_KEY is not set; API search may fail.")

# Database path - use absolute path to ensure consistency
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "library.db")

# Upload configuration
UPLOAD_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB max file size

# Ensure upload folder exists
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# ---------------- DB helpers ----------------
def get_db():
    conn = sqlite3.connect(DB_PATH)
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

    # Book tags table for individual tag management with colors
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
    sort_by = request.args.get("sort", "recent")  # recent, title, author
    tag_filter = request.args.get("tag", "").strip()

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
    elif sort_by == "author":
        # Extract last name for sorting (last word in author field)
        order_clause = "ORDER BY SUBSTR(b.author, INSTR(b.author, ' ') + 1) ASC, b.author ASC"
    else:  # recent
        order_clause = "ORDER BY b.id DESC"

    # Build query with optional tag filter
    if tag_filter:
        cur.execute(f"""
            SELECT DISTINCT b.* FROM books b
            JOIN shelf_items si ON si.book_id = b.id
            JOIN book_tags bt ON bt.book_id = b.id
            WHERE si.shelf_id = ? AND bt.tag_name = ?
            {order_clause}
        """, (shelf_id, tag_filter))
    else:
        cur.execute(f"""
            SELECT b.* FROM books b
            JOIN shelf_items si ON si.book_id = b.id
            WHERE si.shelf_id = ?
            {order_clause}
        """, (shelf_id,))
    
    books = cur.fetchall()
    
    # Get all unique tags from books on this shelf
    cur.execute("""
        SELECT DISTINCT bt.tag_name FROM book_tags bt
        JOIN shelf_items si ON si.book_id = bt.book_id
        WHERE si.shelf_id = ?
        ORDER BY bt.tag_name
    """, (shelf_id,))
    all_tags = [row[0] for row in cur.fetchall()]
    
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
    return render_template("index.html", books=books, results=[], shelves=shelves, active_shelf=active_shelf, sort_by=sort_by, tag_filter=tag_filter, all_tags=all_tags, book_tags=book_tags, library_tags=library_tags)

@app.route("/search", methods=["POST"])
def search():
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    query = request.form.get("query", "").strip()
    edition = request.form.get("edition", "US").strip()
    results = []

    if query:
        url = (
            "https://www.googleapis.com/books/v1/volumes"
            f"?q={requests.utils.quote(query)}&langRestrict=en&printType=books&country={edition}&maxResults=12&key={GOOGLE_BOOKS_API_KEY}"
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

@app.route("/search_api", methods=["POST"])
def search_api():
    """API endpoint for AJAX search"""
    query = request.form.get("query", "").strip()
    edition = request.form.get("edition", "US").strip()
    results = []

    if query:
        url = (
            "https://www.googleapis.com/books/v1/volumes"
            f"?q={requests.utils.quote(query)}&langRestrict=en&printType=books&country={edition}&maxResults=12&key={GOOGLE_BOOKS_API_KEY}"
        )
        try:
            r = requests.get(url, timeout=10)
            data = r.json() if r.ok else {}
            for item in data.get("items", []):
                results.append(parse_gbook_item(item))
        except Exception:
            pass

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
                "UPDATE books SET title=?, author=?, genre=?, cover_url=?, edition=? WHERE id=?",
                (title, author, genre, cover_url or "", edition, book_id),
            )
        else:
            cur.execute(
                "INSERT INTO books (title, author, genre, status, cover_url, isbn, edition) VALUES (?, ?, ?, 'unread', ?, ?, ?)",
                (title, author, genre, cover_url, isbn, edition),
            )
            book_id = cur.lastrowid
    else:
        cur.execute("SELECT id FROM books WHERE title = ? AND author = ?", (title, author))
        row = cur.fetchone()
        if row:
            book_id = row[0]
        else:
            cur.execute(
                "INSERT INTO books (title, author, genre, status, cover_url, edition) VALUES (?, ?, ?, 'unread', ?, ?)",
                (title, author, genre, cover_url, edition),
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

def fetch_cover_for_book(title, author):
    """Fetch cover URL from Google Books API"""
    query = f"{title} {author}"
    url = (
        "https://www.googleapis.com/books/v1/volumes"
        f"?q={requests.utils.quote(query)}&langRestrict=en&printType=books&country=US&maxResults=1&key={GOOGLE_BOOKS_API_KEY}"
    )
    try:
        r = requests.get(url, timeout=10)
        if r.ok:
            data = r.json()
            items = data.get("items", [])
            if items:
                parsed = parse_gbook_item(items[0])
                return parsed.get("cover_url", "")
    except Exception:
        pass
    return ""

@app.route("/import_csv", methods=["POST"])
def import_csv():
    import csv
    import io
    from datetime import datetime
    
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    
    if 'csv_file' not in request.files:
        flash("No file provided.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    
    file = request.files['csv_file']
    if file.filename == '':
        flash("No file selected.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    
    if not file.filename.endswith('.csv'):
        flash("Please upload a CSV file.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    
    try:
        # Read CSV file
        stream = io.StringIO(file.stream.read().decode("UTF8"), newline=None)
        csv_reader = csv.DictReader(stream)
        
        conn = get_db()
        cur = conn.cursor()
        added_count = 0
        skipped_count = 0
        books_to_fetch = []
        
        for row in csv_reader:
            # Parse CSV columns
            title = row.get('Title', '').strip()
            author_first = row.get('Author F.', '').strip()
            author_last = row.get('Author L. Name', '').strip()
            
            # Combine author name
            author_parts = [author_first, author_last]
            author = ' '.join(p for p in author_parts if p)
            
            # Skip if missing required fields
            if not title or not author:
                skipped_count += 1
                continue
            
            # Check if book already exists
            cur.execute("SELECT id FROM books WHERE title = ? AND author = ?", (title, author))
            existing = cur.fetchone()
            
            if existing:
                book_id = existing[0]
            else:
                # Insert new book
                cur.execute(
                    "INSERT INTO books (title, author, status, added_date) VALUES (?, ?, 'unread', ?)",
                    (title, author, datetime.now().strftime('%Y-%m-%d'))
                )
                book_id = cur.lastrowid
                added_count += 1
                books_to_fetch.append((book_id, title, author))
            
            # Link to shelf
            cur.execute("INSERT OR IGNORE INTO shelf_items(shelf_id, book_id) VALUES (?,?)", (shelf_id, book_id))
        
        conn.commit()
        
        # Fetch covers for newly added books
        for book_id, title, author in books_to_fetch:
            cover_url = fetch_cover_for_book(title, author)
            if cover_url:
                cur.execute("UPDATE books SET cover_url = ? WHERE id = ?", (cover_url, book_id))
        
        conn.commit()
        conn.close()
        
        if added_count > 0:
            flash(f"Successfully imported {added_count} book{'s' if added_count != 1 else ''} with covers.{' Skipped ' + str(skipped_count) + ' invalid row(s).' if skipped_count > 0 else ''}", "success")
        else:
            flash(f"No new books imported.{' Skipped ' + str(skipped_count) + ' invalid row(s).' if skipped_count > 0 else ''}", "warning")
        
    except Exception as e:
        flash(f"Error importing CSV: {str(e)}", "danger")
    
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/add_tag/<int:book_id>", methods=["POST"])
def add_tag(book_id: int):
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    tag_name = request.form.get("tag_name", "").strip()
    color = request.form.get("color", "gray").strip()
    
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
    
    # Get books without covers
    cur.execute("SELECT id, title, author FROM books WHERE cover_url IS NULL OR cover_url = ''")
    books_without_covers = cur.fetchall()
    conn.close()
    
    updated_count = 0
    for book in books_without_covers:
        book_id, title, author = book[0], book[1], book[2]
        cover_url = fetch_cover_for_book(title, author)
        if cover_url:
            # Open new connection for each update to avoid locking
            conn = get_db()
            cur = conn.cursor()
            cur.execute("UPDATE books SET cover_url = ? WHERE id = ?", (cover_url, book_id))
            conn.commit()
            conn.close()
            updated_count += 1
    
    if updated_count > 0:
        flash(f"Updated {updated_count} book{'s' if updated_count != 1 else ''} with cover images.", "success")
    else:
        flash("No covers found for books missing them.", "info")
    
    return redirect(url_for("index", shelf=shelf_id))

@app.route("/upload_cover/<int:book_id>", methods=["POST"])
def upload_cover(book_id: int):
    """Upload a custom cover image for a book"""
    shelf_id = request.form.get("shelf_id", type=int) or get_default_shelf_id()
    
    # Check if file was uploaded
    if 'cover_file' not in request.files:
        flash("No file uploaded.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    
    file = request.files['cover_file']
    
    # Check if file was selected
    if file.filename == '':
        flash("No file selected.", "danger")
        return redirect(url_for("index", shelf=shelf_id))
    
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
    
    return redirect(url_for("index", shelf=shelf_id))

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
    query = f"{title} {author}"
    url = (
        "https://www.googleapis.com/books/v1/volumes"
        f"?q={requests.utils.quote(query)}&langRestrict=en&printType=books&country={new_edition}&maxResults=5&key={GOOGLE_BOOKS_API_KEY}"
    )
    
    try:
        r = requests.get(url, timeout=10)
        if r.ok:
            data = r.json()
            items = data.get("items", [])
            if items:
                # Use the first result
                parsed = parse_gbook_item(items[0])
                
                # Always update with fresh data from the API
                new_cover = parsed.get("cover_url", "")
                new_genre = parsed.get("genre", "Unknown")
                new_isbn = parsed.get("isbn", "")
                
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
            else:
                flash(f"No {new_edition} edition found for this book.", "warning")
        else:
            flash(f"API error when searching for {new_edition} edition.", "danger")
    except Exception as e:
        flash(f"Error fetching {new_edition} edition: {str(e)}", "danger")
    
    conn.close()
    return redirect(url_for("index", shelf=shelf_id))

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
