# hauslib

A home library app: shelves, tags, covers, barcode scanning. Runs on your computer or on a Raspberry Pi.

## Run it

| Where | Command |
|---|---|
| Mac / Linux | `./run.sh` |
| Windows | `run.bat` (double-click works) |
| Raspberry Pi (on the Pi) | `./deploy/pi-setup.sh` |
| Raspberry Pi (from your computer) | `./deploy/push-to-pi.sh pi@raspberrypi.local` |

The first run asks for the library name and a few other questions, then installs everything and opens the browser. Running it again just starts the app. Add `--reconfigure` to answer the questions again.

Requirements: Python 3.10+ on a computer. On a Pi, a fresh Raspberry Pi OS Lite is all you need (set up Wi-Fi and SSH in Raspberry Pi Imager).

## Who can open it

On a computer, `run.sh`/`run.bat` asks whether other devices on your Wi-Fi can open it (default: only this computer, at `http://localhost:8080`).

The Pi setup asks how people reach it:

1. **Home Wi-Fi only:** `http://hauslib.local`
2. **Home + your devices anywhere** (default): private access through [Tailscale](https://tailscale.com)
3. **Public website, free address:** `https://hauslib.<tailnet>.ts.net` via Tailscale Funnel
4. **Public website on your own domain:** via Cloudflare Tunnel (domain must be on Cloudflare, no port forwarding)

Public options require a password for editing; you can still let visitors browse read-only.

## Admin

`/admin` lets you change the library name, set or remove passwords, turn visitor browsing on or off, set the Google Books key, and download a backup.

- It always opens on the machine running the library (`http://localhost/admin` on the Pi).
- From other devices it needs the admin password.
- Command line: `hauslib-admin status` on the Pi, or `./run.sh admin status` / `run.bat admin status`.
  Commands: `set-admin-password`, `set-password`, `remove-password`, `public-view yes|no`, `set-name "Name"`.

## Adding books

- **Search:** the search box in the top bar.
- **Scan:** plug in a USB barcode scanner and scan a book's barcode anywhere on the page, or use the Scan button. Turn on *Quick add* to shelve a stack of books without clicking.
- **Add manually:** for books search can't find, such as announced books that aren't out yet. These default to the Wishlist and show a "Coming" badge until the release date.
- **Import CSV:** columns `Title`, `Author F.`, `Author L. Name`. Try it with [`demo/books.csv`](demo/books.csv).

Each book records when it was added and how (search, scan, import, manual). Sort by *Date Added* or filter by *Added via*.

## Book data

[Open Library](https://openlibrary.org/developers/api) is used for covers and as the fallback for search and ISBN lookups. It's free and needs no key. Covers are only replaced when the title and author match exactly, so a wrong book's cover is never used. Google Books is used first when you add a key (`GOOGLE_BOOKS_API_KEY` in `.env`, or in `/admin`). Without a key, Google's shared quota is usually used up.

## Data and backups

- Computer: `library.db` in this folder. It's created on first run and is never committed (it's in `.gitignore`).
- Pi: `/var/lib/hauslib/library.db`, backed up nightly to `/var/lib/hauslib/backups` (last 30 kept). `push-to-pi.sh` copies your computer's `library.db` on the first setup. After that, updates never overwrite it.
- Updating the Pi: `git pull && ./deploy/pi-setup.sh`, or re-run `push-to-pi.sh`.

## Security

Editing and admin can each be password-protected. Requests with an unknown `Host` header are rejected (DNS rebinding), and cross-site POSTs are blocked by an `Origin`/`Referer` check (CSRF). The admin page opens without a password only for a browser on the machine running the app.

## License

MIT
