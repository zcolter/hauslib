# hauslib

A small web app for keeping track of the books in our house. It has shelves, tags, covers, and you can scan books in with a USB barcode scanner. I run it on a Raspberry Pi, but it works on any computer.

Built with Python, Flask and SQLite.

## Features

- Search for books and add them to a shelf (Library, Wishlist, or your own)
- Scan barcodes with a USB scanner, or with your phone or laptop camera (the camera button). Turn on quick add to scan a whole stack
- Scanning a book you own shows its details; a new book gets added and opens a form for tags, genre and status
- Mark books To Read or Read, and filter by them
- A page for each book where you can edit everything
- Add books by hand when they aren't in any database yet (preorders, etc.)
- Tags with colors, sorting, filtering by tag or by how a book was added
- Covers from Open Library, or upload your own
- CSV import
- Optional passwords: one to edit, one for the admin page

## Running it

Mac or Linux:

```
./run.sh
```

Windows:

```
run.bat
```

The first time, it sets up a virtualenv, installs requirements and asks a couple of questions (library name, whether other devices on your network can open it). Then it starts the app at http://localhost:8080 and opens your browser.

`./run.sh --reconfigure` asks the questions again. `./run.sh --dev` runs Flask in debug mode.

Needs Python 3.10 or newer.

## Raspberry Pi

Flash Raspberry Pi OS Lite with Raspberry Pi Imager (turn on SSH and Wi-Fi there), then from your computer:

```
./deploy/push-to-pi.sh pi@raspberrypi.local
```

Or clone the repo on the Pi and run `./deploy/pi-setup.sh`.

The setup script installs everything, runs the app as a systemd service on port 80, and backs up the database every night. It also asks how you want to reach it:

1. Home network only (http://hauslib.local)
2. Home network plus your own devices anywhere, through Tailscale
3. Public, using Tailscale Funnel
4. Public on your own domain, using a Cloudflare Tunnel

If you pick a public option it makes you set a password. You can still let people browse without logging in.

To update the Pi later, run `git pull` and `./deploy/pi-setup.sh` again. It won't touch your books.

## Scanning with a camera

Tap the camera button to use the phone's back camera as a barcode scanner. It works in Chrome, Safari and Firefox on phones, and keeps scanning until you close it.

Browsers only allow the camera on secure pages. Open the library at its `https://` address. With setup options 2–4 that's the Tailscale (`https://<name>.<tailnet>.ts.net`) or Cloudflare address. Plain `http://hauslib.local` or `http://<pi-ip>` won't work for the camera, but a USB scanner still does. On the computer running the app, `http://localhost` works too.

Barcode reading uses the browser's built-in reader where it has one. Otherwise it uses [zxing-wasm](https://github.com/Sec-ant/zxing-wasm) (MIT), which is bundled in `static/vendor/`, so it also works offline.

## Admin

Go to `/admin` to change the library name, passwords, the Google Books key, and to download a backup. On the machine running the app it opens without a password. From anywhere else you need the admin password.

There's also a command line version:

```
./run.sh admin status          # or hauslib-admin status on the Pi
./run.sh admin set-password
./run.sh admin set-admin-password
```

## Book data

Book info and covers come from [Open Library](https://openlibrary.org/developers/api), which is free and doesn't need a key. If you add a Google Books API key, search tries Google first. When fetching covers it only uses a match if the title and author line up, so you don't end up with the wrong book's cover.

## Notes

- Your books live in `library.db`. It's in `.gitignore`. On the Pi it's in `/var/lib/hauslib/`.
- `demo/books.csv` is a sample file for trying the CSV import.
- Requests with an unknown Host header and cross-site form posts are rejected.

## License

MIT
