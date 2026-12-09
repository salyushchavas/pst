# PST Viewer (Outlook File Viewer)

Opens old Outlook `.pst` and `.ost` files without Outlook: read, search, filter and sort email, calendar,
contacts and tasks, download attachments, and save a readable copy (web pages, `.eml` files or a spreadsheet
list). Password-protected files open without the password. Nothing is kept: everything read from a file is
deleted automatically.

The same program runs in two ways:

| | Desktop app (each person's computer) | Office website (one server) |
|---|---|---|
| How people get it | "Get the app" on the office website | open the site in any browser, phones included |
| The file | read where it is: not copied, uploaded or changed | uploaded (resumable) to the server; size limited by its disk |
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

* **Docker:** `docker compose up -d` (see `compose.yaml`). The container starts as root only to give the work
  folder to its own user (uid 10001), then runs as that user with a read-only file system.
* **Railway:** see "Deploy on Railway" below.
* **Linux service:** `pip install .` into a virtual environment, then use `deploy/pst-viewer.service` (systemd,
  sandboxed: it can only write to `/var/lib/pst-viewer`, and it cleans up after itself even if it is killed).
* **Windows server:** unzip the Windows download and run `"Start PST Viewer.bat" --server --port 8080`
  (see "Windows server" below). Nothing needs installing.
* **By hand:** `python -m venv .venv && .venv/bin/pip install . && PSTV_WORK_DIR=/srv/pst-viewer .venv/bin/pst-viewer --server --port 8080`

Set an access code of **at least 8 characters** (letters and digits) with `PSTV_ACCESS_CODE`. Wrong codes are
limited per address and for the whole site, but a short code (like 4 digits) can still be guessed over hours.

The server answers only to known host names, which blocks "DNS rebinding" attacks. Known names are: this
computer's own names, `localhost`, anything typed as an IP address, and the names in `PSTV_ALLOWED_HOSTS`
(comma-separated; `*.example.com` allows subdomains, `*` turns the check off). If people use another name
(a DNS alias, or the public name of your reverse proxy), add it there. Refused names are logged.

`GET /healthz` answers `{"ok": true, ...}` with files open, `busy` (uploading or being read), `queue` and
`low_disk`. In server mode it answers 503 when free space falls below `PSTV_DISK_RESERVE_GB`. The website never
shows how much space the server has (not on the page, in `/api/config` or in `/healthz`); check that on the server.

### Behind a reverse proxy (HTTPS)

HTTPS is strongly recommended; it is also what lets phones and Chrome offer "Install app". Start the viewer with
`--proxy`: it then listens on 127.0.0.1 (unless you give `--host`) and reads `X-Forwarded-For` and
`X-Forwarded-Proto` only from the proxy's address (`PSTV_PROXY_IPS`, default `127.0.0.1,::1`; ranges like
`172.16.0.0/12` work). The visitor's address is the rightmost one that is not a trusted proxy, so addresses a
visitor adds to the header are ignored. Cookies become `Secure` with the `__Host-` prefix automatically when
the proxy says the request was HTTPS. Example for nginx:

```nginx
server {
    listen 443 ssl;
    server_name pst.example.com;                 # also: PSTV_ALLOWED_HOSTS=pst.example.com
    client_max_body_size 600m;                   # one upload piece (16 MB by default, 512 MB at most)
    proxy_request_buffering off;                 # stream uploads straight through
    proxy_buffering off;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Browsers may send upload pieces packed with gzip (`Content-Encoding: gzip`), which makes uploads of mailboxes
about 2 to 3 times faster on slow links. nginx passes such request bodies through unchanged (it has no gunzip
for requests by default), and `client_max_body_size` counts the packed size.

If your proxy puts the visitor's address in one header it always overwrites (such as `X-Real-IP` or
`CF-Connecting-IP`), set `PSTV_CLIENT_IP_HEADER` to that header's name instead.

### Deploy on Railway

The Docker image works on Railway as it is. Your mailboxes are uploaded to Railway's servers (in the region you
pick) and stored there while they are open, so check this is allowed for the data you handle. The desktop app
never uploads anything.

1. New project, "Deploy from GitHub repo", choose this repository. Then in the service's **Settings**, under
   Source, set **Root Directory** to `pst-viewer`. Railway then finds the `Dockerfile` by itself. (Without this
   setting the build stops with "Railpack failed to prepare the build".) The first build takes about 5 minutes,
   because it also builds the Windows, Mac and Linux downloads that the home page offers.
2. In the service's **Variables**, add `PSTV_ACCESS_CODE` (8 or more characters) if only your staff should use it.
   Recommended: `PSTV_MAX_FILE_GB` (for example `10`), which the home page states as the biggest file people
   can upload, pointing bigger files to the desktop app; keep it at or below (volume size - 0.5 GB) / 2.2. Optional:
   `PSTV_ALLOWED_HOSTS` for a custom domain, `RAILWAY_DEPLOYMENT_DRAINING_SECONDS=15`.
3. Add a **Volume** mounted at `/data`. Uploads and what is read from them live there while in use; size it at
   about 2.2 times the largest file. (The image gives the folder to its own user; no `RAILWAY_RUN_UID` needed.)
   The biggest file the site takes is (volume size - 2 GB kept free) / 2.2. On the Hobby plan the volume is at
   most 5 GB, so that is about 1.3 GB; with `PSTV_DISK_RESERVE_GB=0.5` about 2 GB. For bigger files use a Pro
   volume, or the desktop app (no size limit, nothing uploaded). The site does not show these numbers: a file
   that can never fit is refused at once, with a pointer to the desktop app.
4. In **Settings**: under Networking, "Generate Domain"; under Deploy, set the healthcheck path to `/healthz`
   and the restart policy to "On failure".

What the app does by itself on Railway: it listens on Railway's `PORT`, accepts its public domain
(`RAILWAY_PUBLIC_DOMAIN`) and the health check host, trusts Railway's edge proxy and takes the visitor's address
from `X-Real-IP` (Railway's edge overwrites it, and its proxy addresses are not published, so every peer is
treated as the proxy). Because of that, do not enable a TCP proxy for this service. Railway allows each upload
request at most 5 minutes, which is plenty for the 16 MB pieces the browser sends.

Config-as-code (`railway.json`) is deprecated by Railway and new services cannot use it, so the settings above
are made in the dashboard.

### Windows server

Run `"Start PST Viewer.bat" --server --port 8080` (with `--server` the starter never waits for a key press, so
it suits scheduled tasks). Open the port: `netsh advfirewall firewall add rule name="PST Viewer" dir=in
action=allow protocol=TCP localport=8080`. To run it as a service, use [WinSW](https://github.com/winsw/winsw)
with `PSTViewer.xml` next to `WinSW.exe`:

```xml
<service>
  <id>PSTViewer</id>
  <name>PST Viewer</name>
  <executable>C:\PST Viewer\runtime\windows-x64\python\python.exe</executable>
  <arguments>-I -X utf8 -m pstviewer --server --host 0.0.0.0 --port 8080</arguments>
  <env name="PSTV_WORK_DIR" value="D:\pst-viewer"/>
  <env name="PSTV_ACCESS_CODE" value="change-me-please"/>
  <env name="PSTV_LOG_FILE" value="D:\pst-viewer\viewer.log"/>
  <stoptimeout>20 sec</stoptimeout>
  <onfailure action="restart" delay="5 sec"/>
</service>
```

(or with NSSM: `nssm install PSTViewer "C:\PST Viewer\runtime\windows-x64\python\python.exe" -I -X utf8 -m
pstviewer --server --host 0.0.0.0 --port 8080`, then `nssm set PSTViewer AppEnvironmentExtra PSTV_WORK_DIR=D:\pst-viewer`).

### Upgrading without interrupting anyone

1. Run `pst-viewer --drain` with the same `PSTV_WORK_DIR` (Docker: `docker compose exec pst-viewer pst-viewer --drain`).
   The site stops taking new files; files already open keep working, and the page can show `"draining": true`.
2. Wait until `/healthz` shows `"busy": 0` (and `"files_open": 0` if nobody should lose an open file).
3. Restart or upgrade. A restart deletes every file, and the new copy takes files again.

### The work folder

Files live in a `pst-viewer-work` folder that the viewer makes inside `PSTV_WORK_DIR` (default: your user's cache
folder: `~/Library/Caches` on Mac, `$XDG_CACHE_HOME` or `~/.cache` on Linux, `%LOCALAPPDATA%` on Windows). Only
this user can read it (folders 0700, files 0600). The viewer refuses a `PSTV_WORK_DIR` that belongs to another
user or that other users can write to, and refuses a `pst-viewer-work` folder that holds files it did not make.
It never deletes anything outside that folder. Each running copy uses its own locked subfolder, so two copies
never delete each other's files, and leftovers of copies that crashed are removed at the next start (or with
`pst-viewer --cleanup`).

### Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `PSTV_MODE` | local | `server` is the same as `--server` |
| `PSTV_HOST` | 127.0.0.1 (0.0.0.0 with `--server` without `--proxy`) | address to listen on |
| `PSTV_PORT` | `PORT` (server mode), then 8080 | port to listen on |
| `PSTV_WORK_DIR` | user's cache folder | the viewer makes its own `pst-viewer-work` folder in it; give it plenty of space |
| `PSTV_ACCESS_CODE` | none | if set, people must type this code (use 8 or more characters) |
| `PSTV_ACCESS_HOURS` | `PSTV_MAX_HOURS` | how long an entered code stays valid in a browser |
| `PSTV_ACCESS_TRIES_PER_IP` | 20 | wrong codes allowed per address in 15 minutes |
| `PSTV_ACCESS_TRIES_TOTAL` | 200 | wrong codes allowed from everyone together in 15 minutes |
| `PSTV_ALLOWED_HOSTS` | none | extra host names the site answers to (see above) |
| `PSTV_PROXY` | 0 | 1 is the same as `--proxy` |
| `PSTV_PROXY_IPS` | 127.0.0.1,::1 | addresses or ranges of the reverse proxy (`--proxy-ip`); `*` = any (only if nothing else can reach the port) |
| `PSTV_CLIENT_IP_HEADER` | none (X-Forwarded-For) | a header that holds the visitor's address, set by the proxy (e.g. `X-Real-IP`) |
| `PSTV_SECURE_COOKIES` | 0 | 1 forces Secure cookies even if the proxy does not send `X-Forwarded-Proto` |
| `PSTV_IDLE_MINUTES` | 30 | a file is deleted this long after its browser tab is closed |
| `PSTV_MAX_HOURS` | 12 | a file is always deleted after this long |
| `PSTV_UPLOAD_STALL_MINUTES` | 30 | an unfinished upload that receives nothing for this long is deleted |
| `PSTV_MAX_FILE_GB` | 0 | the biggest file people may upload; the home page states it and points bigger files to the desktop app. 0 means no fixed limit (only free space limits the size, and no number is shown) |
| `PSTV_DISK_RESERVE_GB` | 2 | free space always kept on the disk |
| `PSTV_SPACE_FACTOR` | 2.2 | disk space needed per byte of upload (file plus what is read from it) |
| `PSTV_CHUNK_MB` | 16 | size of the upload pieces the browser sends |
| `PSTV_MAX_PARALLEL_JOBS` | 2 | files read at the same time; others wait their turn |
| `PSTV_MAX_SESSIONS_PER_BROWSER` | 5 | files one browser can have open |
| `PSTV_MAX_UPLOADS_PER_IP` | 10 | unfinished uploads from one address at the same time |
| `PSTV_UPLOAD_PROBES_PER_IP` | 20 | uploads refused for space or cancelled before any data, per address per 15 minutes (stops scripts from measuring the server's space) |
| `PSTV_WORKER_MEMORY_GB` | 6 | memory limit for reading one file (Linux only; Mac and Windows have no such limit) |
| `PSTV_READ_MINUTES_MIN` | 60 | reading a file (or preparing a download) is stopped after this long, or... |
| `PSTV_READ_MINUTES_PER_GB` | 10 | ...this many minutes per GB of file, whichever is longer |
| `PSTV_STALL_MINUTES` | 10 | reading is stopped if it makes no progress for this long (0 = never) |
| `PSTV_EXIT_WHEN_IDLE_MINUTES` | 10 | desktop app: stop this long after the last tab was closed (0 = never) |
| `PSTV_IMPORT_DIR` | none | a folder IT can drop huge files into; they open on the site without an upload |
| `PSTV_DOWNLOADS_DIR` | `dist/downloads` | desktop app downloads offered on the site |
| `PSTV_LOG_FILE` | none | also write the log to this file (session id prefixes, states and exit codes; never file names) |

### The desktop app and other programs on the same computer

The desktop app opens the browser with a one-time start link. Every request to the viewer needs the cookie that
link sets, so other programs and other users of the same computer (for example on a shared Windows terminal
server) cannot use it, and it answers only to `localhost`. If the page says "Start PST Viewer again", start it
again from its icon: a second start finds the running copy (whatever port it uses) and opens it.

### Build the desktop app downloads

```sh
python packaging/build_bundles.py            # Windows, Mac and Linux, from any one computer
```

The Docker image (and so Railway and `docker compose`) builds them by itself while the image is built; add
`--build-arg DOWNLOADS=0` to `docker build` to leave them out. To build them on a computer instead:
needs internet access and [`uv`](https://docs.astral.sh/uv/). Each download carries its own Python and the
libraries prebuilt for that system, so nothing has to be installed on staff computers. The site lists whatever is
in `dist/downloads` (`SHA256SUMS.txt` there has the checksums). The Python inside them is a fixed, checked
release (`PBS_TAG` in `packaging/build_bundles.py`). Every download includes `THIRD-PARTY-NOTICES.txt`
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
