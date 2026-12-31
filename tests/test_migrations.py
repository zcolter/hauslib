import os
import sqlite3

import pytest

from conftest import connect, hauslib

# The oldest schema in the wild: no edition/added_via/release_date/finished_date, no settings
LEGACY_V0 = """
CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, author TEXT NOT NULL, genre TEXT,
    status TEXT DEFAULT 'unread', added_date TEXT, tags TEXT, cover_url TEXT, isbn TEXT UNIQUE);
CREATE TABLE shelves (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE);
CREATE TABLE shelf_items (id INTEGER PRIMARY KEY AUTOINCREMENT, shelf_id INTEGER NOT NULL, book_id INTEGER NOT NULL,
    UNIQUE(shelf_id, book_id), FOREIGN KEY(shelf_id) REFERENCES shelves(id) ON DELETE CASCADE,
    FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE);
CREATE TABLE book_tags (id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER NOT NULL, tag_name TEXT NOT NULL,
    color TEXT DEFAULT 'gray', UNIQUE(book_id, tag_name), FOREIGN KEY(book_id) REFERENCES books(id) ON DELETE CASCADE);
INSERT INTO books (title, author, added_date) VALUES ('Dune', 'Frank Herbert', '2024-01-01');
INSERT INTO shelves (name) VALUES ('Library');
INSERT INTO shelf_items (shelf_id, book_id) VALUES (1, 1);
INSERT INTO shelf_items (shelf_id, book_id) VALUES (1, 99);
INSERT INTO book_tags (book_id, tag_name) VALUES (1, 'scifi');
INSERT INTO book_tags (book_id, tag_name) VALUES (99, 'orphan');
"""


def schema(path):
    conn = connect(path)
    rows = sorted((r["type"], r["name"]) for r in conn.execute(
        "SELECT type, name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
    conn.close()
    return rows


def columns(path, table):
    conn = connect(path)
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    conn.close()
    return cols


def make_db_at(path, version):
    """A legacy v0 library, migrated up to `version` only."""
    conn = connect(path)
    conn.executescript(LEGACY_V0)
    conn.commit()
    conn.close()
    if version:
        conn = connect(path)
        saved = hauslib.MIGRATIONS
        try:
            hauslib.MIGRATIONS = [m for m in saved if m[0] <= version]
            hauslib.migrate(conn)
        finally:
            hauslib.MIGRATIONS = saved
        conn.close()


def test_fresh_db_is_latest(db_path):
    hauslib.ensure_schema()
    conn = connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == hauslib.SCHEMA_VERSION
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert {r[0] for r in conn.execute("SELECT name FROM shelves")} == {"Library", "Wishlist"}
    conn.close()
    assert not os.path.exists(hauslib.BACKUP_DIR)  # nothing to back up yet


@pytest.mark.parametrize("version", [v for v, _ in hauslib.MIGRATIONS[:-1]] + [0])
def test_old_version_upgrades_cleanly(db_path, tmp_path, version):
    make_db_at(db_path, version)
    hauslib.ensure_schema()

    fresh = str(tmp_path / "fresh.db")
    hauslib.DB_PATH = fresh
    hauslib.ensure_schema()
    hauslib.DB_PATH = db_path

    assert schema(db_path) == schema(fresh)
    for table in ("books", "shelves", "shelf_items", "book_tags", "settings", "loans"):
        assert columns(db_path, table) == columns(fresh, table)
    conn = connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == hauslib.SCHEMA_VERSION
    assert [tuple(r) for r in conn.execute("SELECT title, added_via FROM books")] == [("Dune", "import")]
    assert conn.execute("SELECT COUNT(*) FROM shelf_items WHERE book_id = 99").fetchone()[0] == 0
    assert [tuple(r) for r in conn.execute("SELECT tag_name FROM book_tags")] == [("scifi",)]
    conn.close()
    backups = os.listdir(hauslib.BACKUP_DIR)
    assert any(b.startswith(f"before-migrate-v{version}-") for b in backups)


def test_up_to_date_db_is_left_alone(db_path):
    hauslib.ensure_schema()
    assert hauslib.migrate(hauslib.get_db()) == []
    assert not os.path.exists(hauslib.BACKUP_DIR)


def test_failed_migration_rolls_back(db_path, monkeypatch):
    hauslib.ensure_schema()

    def broken(cur):
        cur.execute("CREATE TABLE half_done (x)")
        raise RuntimeError("boom")

    monkeypatch.setattr(hauslib, "MIGRATIONS", hauslib.MIGRATIONS + [(hauslib.SCHEMA_VERSION + 1, broken)])
    with pytest.raises(RuntimeError):
        hauslib.migrate(hauslib.get_db())
    conn = connect(db_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == hauslib.SCHEMA_VERSION
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'half_done'").fetchone()
    conn.close()


def test_foreign_keys_cascade(db_path):
    hauslib.ensure_schema()
    conn = hauslib.get_db()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.execute("INSERT INTO books (title, author) VALUES ('Emma', 'Jane Austen')")
    conn.execute("INSERT INTO shelf_items (shelf_id, book_id) VALUES (1, 1)")
    conn.execute("INSERT INTO book_tags (book_id, tag_name) VALUES (1, 'classic')")
    conn.execute("INSERT INTO loans (book_id, borrower, lent_date) VALUES (1, 'Sam', '2026-12-01')")
    conn.execute("DELETE FROM books WHERE id = 1")
    for table in ("shelf_items", "book_tags", "loans"):
        assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO book_tags (book_id, tag_name) VALUES (42, 'nope')")
    conn.close()


def test_backup_snapshot_is_standalone(db_path, tmp_path):
    hauslib.ensure_schema()
    dest = str(tmp_path / "snap.db")
    hauslib.snapshot_db(dest)
    conn = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    assert conn.execute("PRAGMA user_version").fetchone()[0] == hauslib.SCHEMA_VERSION
    conn.close()
