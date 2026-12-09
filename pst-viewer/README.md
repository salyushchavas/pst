# PST Viewer (Outlook File Viewer)

Opens old Outlook `.pst` and `.ost` files without Outlook: read, search, filter and sort email, calendar,
contacts and tasks, download attachments, and save a readable copy (web pages, `.eml` files or a spreadsheet
list). Password-protected files open without the password. Nothing is kept: everything read from a file is
deleted automatically.

The same program runs in two ways:

| | Desktop app (each person's computer) | Office website (one server) |
|---|---|---|
| How people get it | "Get the app" on the office website | open the site in any browser, phones included |
| The file | read where it is: not copied, uploaded or changed | uploaded (any size, resumable) to the server |
| Speed for very large files | fastest, no upload | limited by the network |
| Internet needed | no | no (office network only) |

## For staff

* **Website:** open the address IT gives you, click "Choose file", pick the `.pst` or `.ost` file.
* **Desktop app:** on the website click "Get the app", download the one for your computer and follow
  "How to start it after downloading". Windows: extract the zip, double-click "Start PST Viewer".
  Mac: unzip, double-click "Start PST Viewer" (the first time: System Settings, Privacy & Security, "Open Anyway").
* **Phone or tablet:** use the website. Safari: Share, then "Add to Home Screen". Android Chrome: menu, then "Install app".
* "Remove file" (website) erases the uploaded copy at once. "Close file" (desktop app) clears what the viewer read.
  Neither ever changes the Outlook file itself.

## For IT

### Run the office website

Pick one:

* **Docker:** `docker compose up -d` (see `compose.yaml`; the container runs as a non-root user with a read-only
  file system, and uploads live in the `work` volume).
* **Linux service:** `pip install .` into a virtual environment, then use `deploy/pst-viewer.service` (systemd,
  sandboxed: it can only write to `/var/lib/pst-viewer`).
* **Windows server:** unzip the Windows download and run `"Start PST Viewer.bat" --server --port 8080`, for example
  from Task Scheduler "At startup". Nothing needs installing.
* **By hand:** `python -m venv .venv && .venv/bin/pip install . && PSTV_WORK_DIR=/srv/pst-viewer/work .venv/bin/pst-viewer --server --port 8080`

Put it behind your HTTPS reverse proxy (then add `--proxy` and `PSTV_SECURE_COOKIES=1`). HTTPS is also what lets
phones and Chrome offer "Install app". `GET /healthz` answers `{"ok": true}` for monitoring.

Settings (environment variables):

| Variable | Default | Meaning |
|---|---|---|
| `PSTV_WORK_DIR` | system temp folder | where uploads and what is read from them live while in use; give it plenty of space |
| `PSTV_ACCESS_CODE` | none | if set, people must type this code before using the site |
| `PSTV_IDLE_MINUTES` | 30 | a file is deleted this long after its browser tab is closed |
| `PSTV_MAX_HOURS` | 12 | a file is always deleted after this long |
| `PSTV_MAX_FILE_GB` | 0 | 0 means no fixed limit; only free disk space limits the size |
| `PSTV_DISK_RESERVE_GB` | 2 | free space always kept on the disk |
| `PSTV_MAX_PARALLEL_JOBS` | 2 | files read at the same time; others wait their turn |
| `PSTV_MAX_SESSIONS_PER_BROWSER` | 5 | files one browser can have open |
| `PSTV_WORKER_MEMORY_GB` | 6 | memory limit for reading one file (Linux/Mac) |
| `PSTV_IMPORT_DIR` | none | a folder IT can drop huge files into; they open on the site without an upload |
| `PSTV_DOWNLOADS_DIR` | `dist/downloads` | desktop app downloads offered on the site |

### Build the desktop app downloads

```sh
python packaging/build_bundles.py            # Windows, Mac and Linux, from any one computer
```

Needs internet access and [`uv`](https://docs.astral.sh/uv/). Each download carries its own Python and the
libraries prebuilt for that system, so nothing has to be installed on staff computers. The site lists whatever is
in `dist/downloads` (`SHA256SUMS.txt` there has the checksums). Every download includes `THIRD-PARTY-NOTICES.txt`
with the licence of each bundled component (two are LGPL-3.0 and are shipped as separate, replaceable files).

### Putting the desktop app on staff computers without warnings

Files downloaded from the internet get a "first run" warning because the app is not signed by a publisher that
Windows or macOS knows. To skip it for staff:

* **Managed computers (Intune, Jamf, SCCM, Group Policy):** copy the unzipped folder to the computers with your
  management tool and add a shortcut to "Start PST Viewer". Files copied this way are not marked as downloaded,
  so no warning appears.
* **Windows, by hand:** before extracting, right-click the zip, choose Properties, tick "Unblock", click OK.
* **Mac, by hand:** after unzipping, run `xattr -dr com.apple.quarantine "PST Viewer"` once in Terminal.

### Tests

```sh
.venv/bin/pip install -e ".[test]" && .venv/bin/python -m pytest -q
```
