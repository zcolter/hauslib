import sqlite3

def create_db():
    # Connect to the database (it will create the file if it doesn't exist)
    conn = sqlite3.connect('library.db')
    cursor = conn.cursor()

    # Create the books table if it doesn't exist
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS books (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        author TEXT NOT NULL,
        genre TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'unread',
        added_date TEXT NOT NULL,
        tags TEXT
    );
    ''')

    # Commit and close the connection
    conn.commit()
    conn.close()
    print("Database and 'books' table created successfully.")

if __name__ == '__main__':
    create_db()
