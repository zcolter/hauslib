from datetime import date, timedelta

from conftest import connect, hauslib


def add_book(db_path, title="Dune"):
    conn = connect(db_path)
    cur = conn.execute("INSERT INTO books (title, author, isbn) VALUES (?, 'Frank Herbert', '9780441013593')", (title,))
    conn.execute("INSERT INTO shelf_items (shelf_id, book_id) VALUES (1, ?)", (cur.lastrowid,))
    conn.commit()
    conn.close()
    return cur.lastrowid


def test_lend_and_return(client, db_path):
    book = add_book(db_path)
    r = client.post(f"/api/book/{book}/lend", data={"borrower": "  Sam   Lee ", "due_date": "2099-01-01", "note": "careful"})
    assert r.status_code == 200 and "Lent to <strong>Sam Lee</strong>" in r.json["html"]

    assert client.post(f"/api/book/{book}/lend", data={"borrower": "Alex"}).status_code == 409

    page = client.get("/?lent=1").get_data(as_text=True)
    assert "Lent out <span class=\"count\">1</span>" in page and "Sam Lee · today" in page

    r = client.post(f"/api/book/{book}/return")
    assert r.status_code == 200 and r.json["borrower"] == "Sam Lee" and "History (1)" in r.json["html"]
    assert client.post(f"/api/book/{book}/return").status_code == 404

    conn = connect(db_path)
    loan = conn.execute("SELECT * FROM loans").fetchone()
    assert (loan["borrower"], loan["due_date"], loan["note"], loan["returned_date"]) == \
        ("Sam Lee", "2099-01-01", "careful", date.today().isoformat())
    conn.close()

    # Past borrowers are suggested, and the book can go out again
    assert '<option value="Sam Lee">' in client.get(f"/book/{book}").get_data(as_text=True)
    assert client.post(f"/api/book/{book}/lend", data={"borrower": "Alex"}).status_code == 200


def test_lend_validation(client, db_path):
    book = add_book(db_path)
    assert client.post(f"/api/book/{book}/lend", data={"borrower": " "}).status_code == 400
    assert client.post(f"/api/book/{book}/lend", data={"borrower": "Sam", "lent_date": "2026-12-10",
                                                       "due_date": "2026-12-01"}).status_code == 400
    assert client.post("/api/book/999/lend", data={"borrower": "Sam"}).status_code == 404


def test_scan_lookup_reports_loan(client, db_path, monkeypatch):
    book = add_book(db_path)
    lent = (date.today() - timedelta(days=21)).isoformat()
    client.post(f"/api/book/{book}/lend", data={"borrower": "Sam", "lent_date": lent})
    monkeypatch.setattr(hauslib, "lookup_isbn", lambda isbn: {"title": "Dune", "author": "Frank Herbert", "isbn": isbn})
    r = client.get("/lookup_isbn?isbn=9780441013593")
    assert r.json["owned"]["loan"] == {"borrower": "Sam", "lent_date": lent, "age": "3 weeks"}


def test_delete_loan_entry(client, db_path):
    book = add_book(db_path)
    client.post(f"/api/book/{book}/lend", data={"borrower": "Sam"})
    conn = connect(db_path)
    loan_id = conn.execute("SELECT id FROM loans").fetchone()[0]
    conn.close()
    r = client.post(f"/api/loan/{loan_id}/delete")
    assert r.status_code == 200 and "Lend</summary>" in r.json["html"]


def test_borrower_hidden_from_public_view(client, db_path, monkeypatch):
    book = add_book(db_path)
    client.post(f"/api/book/{book}/lend", data={"borrower": "Sam"})
    monkeypatch.setattr(hauslib, "can_edit", lambda: False)
    monkeypatch.setattr(hauslib, "public_view", lambda: True)
    for url in ("/", f"/book/{book}"):
        page = client.get(url).get_data(as_text=True)
        assert "Lent out" in page and "Sam" not in page


def test_loan_age():
    today = date.today()
    ago = lambda d: hauslib.loan_age((today - timedelta(days=d)).isoformat())  # noqa: E731
    assert [ago(0), ago(1), ago(6), ago(14), ago(65), ago(400)] == ["today", "1 day", "6 days", "2 weeks", "2 months", "1 year"]
    assert hauslib.loan_age(None) == ""
