import library_manager

def main_menu():
    print("\n--- Home Library ---")
    print("1. Add a book")
    print("2. Search books")
    print("3. Mark a book as read")
    print("4. List all books")
    print("5. Quit")

    choice = input("Choose an option: ")
    return choice

def main():
    while True:
        choice = main_menu()

        if choice == '1':
            title = input("Enter book title: ")
            author = input("Enter author: ")
            genre = input("Enter genre: ")
            tags = input("Enter tags (comma separated): ")
            library_manager.add_book(title, author, genre, tags)

        elif choice == '2':
            search_term = input("Enter a search term: ")
            results = library_manager.search_books(search_term)
            for book in results:
                print(book)

        elif choice == '3':
            book_id = input("Enter the book ID to mark as read: ")
            library_manager.mark_as_read(int(book_id))

        elif choice == '4':
            books = library_manager.list_books()
            for book in books:
                print(book)

        elif choice == '5':
            print("Exiting...")
            break

        else:
            print("Invalid choice. Try again.")

if __name__ == "__main__":
    main()
