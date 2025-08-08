import sqlite3

# Function to create the database and books table
def create_database():
    with sqlite3.connect('library.db') as conn:
        c = conn.cursor()
        c.execute('''
        CREATE TABLE IF NOT EXISTS books (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            genre TEXT,
            status TEXT DEFAULT 'unread',
            added_date TEXT,
            tags TEXT,
            cover_url TEXT,
            isbn TEXT
        )
        ''')
        conn.commit()

# Function to add a book to the database
def add_book_to_db(title, author, genre, status, added_date, tags, cover_url, isbn):
    with sqlite3.connect('library.db') as conn:
        c = conn.cursor()
        c.execute('''
        INSERT INTO books (title, author, genre, status, added_date, tags, cover_url, isbn)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (title, author, genre, status, added_date, tags, cover_url, isbn))
        conn.commit()

# Function to fetch all books from the database
def fetch_all_books():
    with sqlite3.connect('library.db') as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM books')
        books = c.fetchall()
    return books

# Initialize the database
create_database()
