import sqlite3
import datetime

# Connect to the SQLite database
conn = sqlite3.connect('library.db')
cursor = conn.cursor()

# Function to add a new book to the database
def add_book(title, author, genre, status='unread', tags=None, cover_url=None, isbn=None):
    added_date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    # Check if the book with the same ISBN already exists
    cursor.execute("SELECT * FROM books WHERE isbn = ?", (isbn,))
    existing_book = cursor.fetchone()
    
    if existing_book:
        print(f"Book with ISBN {isbn} already exists.")
        return
    
    # Insert the new book into the database
    cursor.execute('''
    INSERT INTO books (title, author, genre, status, added_date, tags, cover_url, isbn)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (title, author, genre, status, added_date, tags, cover_url, isbn))
    
    conn.commit()
    print(f"Book '{title}' by {author} added to the library.")

# Function to display all books in the library
def display_books():
    cursor.execute("SELECT id, title, author, genre, status, added_date, tags, cover_url, isbn FROM books")
    books = cursor.fetchall()
    
    if not books:
        print("No books in the library.")
        return
    
    for book in books:
        print(f"ID: {book[0]}")
        print(f"Title: {book[1]}")
        print(f"Author: {book[2]}")
        print(f"Genre: {book[3]}")
        print(f"Status: {book[4]}")
        print(f"Added Date: {book[5]}")
        print(f"Tags: {book[6]}")
        print(f"Cover URL: {book[7]}")
        print(f"ISBN: {book[8]}")
        print("-" * 40)

# Example usage: Add a book and display all books
add_book(
    title="The Great Gatsby",
    author="F. Scott Fitzgerald",
    genre="Fiction",
    status="unread",
    tags="classic, 1920s",
    cover_url="https://example.com/greatgatsby.jpg",
    isbn="978-3-16-148410-0"
)

# Display all books
display_books()

# Close the connection when done
conn.close()
