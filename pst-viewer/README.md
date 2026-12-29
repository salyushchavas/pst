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
| Internet needed | no | no (office network only); only "Ask the mailbox" needs it, and only when IT switches it on |

## For staff

* **Website:** open the address IT gives you, click "Choose file", pick the `.pst` or `.ost` file.
* **Desktop app:** on the website click "Get the app", download the one for your computer and follow
  "How to start it after downloading". Windows: extract the zip, double-click "Start PST Viewer".
  Mac: unzip, double-click "Start PST Viewer" (the first time: System Settings, Privacy & Security, "Open Anyway").
* **Phone or tablet:** use the website. Safari: Share, then "Add to Home Screen". Android Chrome: menu, then "Install app".
* "Remove file" (website) erases the uploaded copy at once. "Close file" (desktop app) clears what the viewer read.
  Neither ever changes the Outlook file itself.
* **Ask** (website, when IT has switched it on): type a question such as "Java placements in 2024 with client and
  rate" and get a table you can check, change and download. See "Ask the mailbox" below.

## Ask the mailbox

Ask turns a question about an open mailbox into a table, for example "Java placements in 2024 with client and
rate", "Every submission for Salesforce roles last year", "Everyone in this mailbox" or "What do we know about
priya@example.com". It is off unless IT sets a Groq key (see "Switching Ask on" below).

How it works:

1. The first time someone opens Ask on a mailbox, the viewer prepares it (no AI): it reads the text of
   attachments (PDF, Word, PowerPoint, Excel, CSV), tags skills, finds candidates and people, and sets aside
   hotlists and mass emails. This can take a few minutes on a large mailbox.
2. It searches first, without AI, and picks the matching conversations, best first.
3. Only those conversations (and the attachments that matter to them) are sent to the AI service, a few at a
   time, to read. Rows appear while it reads.
4. The program checks every value the AI gives against the exact paragraph it came from. A value that cannot be
   found there goes to "Needs review", never to the answer.

Everything in the table shows where it came from: click a cell to see the email and the sentence, and "Open
email" to read it. Changes such as "hide rate", "sort by start date", "only 2025" or "remove duplicates" happen at
once, with no AI; "Undo" steps back. Every answer downloads as Excel, CSV, PDF or Word, and under "More formats" as
JSON, plain text, a web page, Markdown, a zip of the emails behind it (`.eml` files) or a zip of their attachments
(a zip is offered only when it holds something); typing "as json" or "make it a text file" in the chat gives just
that file, with no AI. "How many by client" (or by any column, or "per month") under a table counts its rows by
that column, with no AI; "show me those emails" under an answer lists exactly the emails it cites. A download made before reading has
finished says "partial" in its file name. A downloaded file holds the data and nothing else: the tables, or the
words of an answer that has none; the question, the notes and the sources stay in the chat. "Everyone in this mailbox" (the
directory) is built from email headers and attachments only, with no AI.

Attachments can be asked for too: "resumes we received from Rhea in 2024", "all PDFs", "attachments named
invoice", "files that mention Java" or "Priya Sharma's resume" list the files themselves, one row per attachment
with the email it came in, each with its own download and all of them in one zip, with no AI. A zip says in
`_index.csv` which email each file came from, and in `_left-out.txt` anything that did not fit.

### What is sent, and to whom

* Ask sends the text of the matching emails and attachments to [Groq](https://groq.com), an outside AI service,
  over HTTPS, so it can read them. Nothing is sent until someone asks a question. With **Moderate** (the default,
  under the typing box) only the conversations the search picked are sent. With **In depth** the whole mailbox is
  sent: every conversation (bulk mail and no-reply notices too), every email of a long thread, every readable
  attachment whole and every tracker row. Before an In depth read, or a big Moderate read (150 conversations or
  more, or estimated to cost more than $0.25: `PSTV_AI_CONFIRM_COST`), Ask shows how many conversations, emails
  and attachments it will send, about how many tokens, what that costs at Groq's list price (`PSTV_AI_PRICE_INPUT`, `PSTV_AI_PRICE_OUTPUT`, dollars per
  million tokens) and how long it takes, and sends nothing until someone presses **Start reading**. On Groq's free
  plan a read also waits for Start when it would take more than 40% of what is left of the day's AI allowance, or
  more than this browser's share of it, and says what part of the day it takes; and so does a change typed under a
  table that makes it read many more conversations ("show every year"). For a table of candidates, conversations carrying a
  tracker spreadsheet that fits the question are read first, and a tracker row's Status ("Active", "Bench",
  "Inactive") says whether that person is placed.
* To spend fewer tokens on the same text, a reply's repeated subject, a signature already sent, quoted copies of
  emails that are themselves in the mailbox and legal boilerplate are never sent; with Moderate, mass mail and
  machine-sent notices are not sent either.
  A quoted email that is not in the mailbox is sent, since it is often the only copy.
* Before anything is sent, ID numbers are hidden for good: SSNs, dates of birth, passport, driver licence, visa,
  I-94 and alien numbers, and bank and card numbers. Names, emails, phone numbers, rates and other dates are sent,
  because they are what the answers are made of.
* Groq's own policies decide what Groq keeps and for how long: read Groq's privacy policy and terms on
  [groq.com](https://groq.com) and check that sending this data to it is allowed for the mailboxes you handle.
  This viewer makes no promise about what Groq retains.
* Ask's results live with the open mailbox and are deleted with it (after 30 minutes with the tab closed, and
  always after 12 hours). The only thing kept outside is a small file of request times, token counts and the limits
  Groq stated, used to stay inside the AI service's limits; it holds no email text.
* The viewer's log never holds email text, subjects, names, addresses, questions, answers or the key.

### How long it takes (free plan)

Groq's free plan allows about 8,000 tokens a minute and about 200,000 a day, refilled over a rolling 24 hours.
Measured live on a test mailbox (gpt-oss-120b): 24 matching conversations took about 15 minutes and about
70,000 tokens, so:

* 70 matching conversations take about 45 minutes;
* roughly 65 to 90 conversations can be read per day on the free plan. This figure is an estimate: it depends on
  how long the AI's answers are, which varies with the mailbox.

When the allowance runs out, Ask pauses, shows when it will continue, and continues by itself while the tab stays
open. Results so far stay on screen and can be downloaded. Only one question is read at a time on the whole
server; others wait their turn, and a long question takes turns with them every 5 minutes. Because a mailbox is
deleted after 12 hours, a question that matches more than about 65 to 90 conversations may not finish on the
free plan: add dates or a client to narrow it, or download what was found. Each question reads at most 400
conversations unless someone says "read more".

### Groq's paid plan

Nothing needs to be set: Groq states its limits in every answer, and Ask uses them from its first answer on. On
the paid plan there is no daily token allowance and the per-minute limit is far higher, so conversations are read
one batch after another without waiting, and the free-plan notes disappear from the page. Groq bills per token
(see the model's page on console.groq.com for the price). Measured on test mailboxes, one conversation costs
about 3,000 tokens (about 1,700 sent, 1,200 answered); a question that reads the most allowed, 400 conversations,
is about 1.2 million tokens. To spend less, set `PSTV_GROQ_TOKENS_PER_DAY` as a daily cap: Ask then pauses there,
as on the free plan.

### Honest limits

* An email that plainly states something false is reported as written. Every row shows its source, so check
  anything important.
* The search finds conversations by skill words, attachment text, candidate names, emails and phone numbers. A
  placement written in unusual words, in a scanned PDF (no text), or in an old `.doc`, `.xls` or `.ppt` file can be
  missed. Set-aside emails (hotlists, mass emails) are shown only as counts.
* One Groq key is used, on the free or the paid plan. Groq applies its limits per organisation; using extra keys
  or accounts to get around them is the kind of use AI services forbid, so check Groq's terms before considering
  it. More capacity means Groq's paid plan (nothing to set; see above) or another AI service.

### Switching Ask on (IT)

1. Create a key at [console.groq.com](https://console.groq.com) and set it as `GROQ_API_KEY` on the server (for
   example in Railway's **Variables**, or `environment:` in `compose.yaml`). The viewer reads it once at start and
   removes it from its environment, so no other process it starts can see it.
2. On any site reachable from the internet, also set `PSTV_ASK_CODE` (8 or more characters). It unlocks Ask alone,
   once per browser session, on top of `PSTV_ACCESS_CODE`. The free allowance is shared by everyone using the
   server, so do not leave Ask open to the public.
3. Restart. The Ask button appears in the viewer, and the panel says plainly that email text is sent to Groq.

If Groq refuses the key, or the server cannot check Groq's certificate, Ask switches itself off and says so in
the panel until the key (or the certificate store) is fixed and the viewer restarted. The desktop app has no Ask
unless a key is set on that computer.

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
| `PSTV_ACCESS_HOURS` | `PSTV_MAX_HOURS`, or 12 | how long an entered code stays valid in a browser |
| `PSTV_ACCESS_TRIES_PER_IP` | 20 | wrong codes allowed per address in 15 minutes |
| `PSTV_ACCESS_TRIES_TOTAL` | 200 | wrong codes allowed from everyone together in 15 minutes |
| `PSTV_ALLOWED_HOSTS` | none | extra host names the site answers to (see above) |
| `PSTV_PROXY` | 0 | 1 is the same as `--proxy` |
| `PSTV_PROXY_IPS` | 127.0.0.1,::1 | addresses or ranges of the reverse proxy (`--proxy-ip`); `*` = any (only if nothing else can reach the port) |
| `PSTV_CLIENT_IP_HEADER` | none (X-Forwarded-For) | a header that holds the visitor's address, set by the proxy (e.g. `X-Real-IP`) |
| `PSTV_SECURE_COOKIES` | 0 | 1 forces Secure cookies even if the proxy does not send `X-Forwarded-Proto` |
| `PSTV_IDLE_MINUTES` | 30 | a file is deleted this long after its browser tab is closed. Time the computer was asleep does not count |
| `PSTV_MAX_HOURS` | 12 on the website, none in the desktop app | a file is always deleted after this long (0 = no such limit) |
| `PSTV_SILENT_HOURS` | 24 | desktop app: a tab that is still open but has been put to sleep by the browser keeps its file this long |
| `PSTV_UPLOAD_STALL_MINUTES` | 30 | an unfinished upload that receives nothing for this long is deleted |
| `PSTV_MAX_FILE_GB` | 0 | the biggest file people may upload; the home page states it and points bigger files to the desktop app. 0 means no fixed limit (only free space limits the size, and no number is shown) |
| `PSTV_DISK_RESERVE_GB` | 2 | free space always kept on the disk |
| `PSTV_SPACE_FACTOR` | 2.2 | disk space needed per byte of upload (file plus what is read from it). The desktop app reads the file where it lies and asks for 0.7 of its size (1.2 for an .ost of Outlook 2013 or later, which is stored packed); if this is set, for 1 less than it says. Reading stops, and says so, when less than half of `PSTV_DISK_RESERVE_GB` is left |
| `PSTV_CHUNK_MB` | 16 | size of the upload pieces the browser sends |
| `PSTV_READ_ALONG` | 2 (0 on Windows) | uploads that are read while they come in, at the same time (0 = every file is read after its upload) |
| `PSTV_MAX_PARALLEL_JOBS` | 2 | files read at the same time; others wait their turn |
| `PSTV_MAX_SESSIONS_PER_BROWSER` | 5 | files one browser can have open |
| `PSTV_MAX_UPLOADS_PER_IP` | 10 | unfinished uploads from one address at the same time |
| `PSTV_UPLOAD_PROBES_PER_IP` | 20 | uploads refused for space or cancelled before any data, per address per 15 minutes (stops scripts from measuring the server's space) |
| `PSTV_WORKER_MEMORY_GB` | 6 | memory limit for reading one file (Linux only; Mac and Windows have no such limit) |
| `PSTV_READ_MINUTES_MIN` | 60 | reading a file (or preparing a download) is stopped after this long, or... |
| `PSTV_READ_MINUTES_PER_GB` | 10 | ...this many minutes per GB of file, whichever is longer |
| `PSTV_STALL_MINUTES` | 10 | reading is stopped if it makes no progress for this long (0 = never) |
| `PSTV_SANDBOX_STRICT` | on for the website, off on a person's own computer | On: Ask runs the Python code its AI writes only when an operating-system sandbox that isolates files (macOS Seatbelt, or Linux Landlock with seccomp) can be applied on top of the in-process checks; without one, or on Linux with seccomp but no Landlock, the code is refused and the log says so (Ask then works with its queries alone). `0` turns this off on the website too |
| `PSTV_EXIT_WHEN_IDLE_MINUTES` | 10 | desktop app: stop this long after the last tab was closed (0 = never) |
| `PSTV_IMPORT_DIR` | none | a folder IT can drop huge files into; they open on the site without an upload |
| `PSTV_DOWNLOADS_DIR` | `dist/downloads` | desktop app downloads offered on the site |
| `PSTV_LOG_FILE` | none | also write the log to this file (session id prefixes, states and exit codes; never file names) |
| `GROQ_API_KEY` | none | switches "Ask the mailbox" on; the one Groq key (read at start, then removed from the environment) |
| `PSTV_ASK_TERMS` | none | what your office means by its words, in plain sentences (up to 1,500 characters), given to the AI with every question; a sentence like "A payroll row that names a client counts as placed" or "Recruiters are never placed" is used as a rule when a question asks for placed people |
| `PSTV_ASK_EFFORT` | `medium` | how hard the AI thinks at each step on a paid plan: `low`, `medium` or `high` (slower and a little dearer) |
| `PSTV_ASK_TURNS` | `1` | the AI keeps what it thought between its steps (paid plan); `0`: each step starts without it, as before |
| `PSTV_ASK_OTHER_WORDS` | `1` | a search also shows emails that say the matter in other words, or name it by a number or a family name (paid plan); `0`: only what holds the words |
| `PSTV_ASK_EVERY_ONE` | `0` | `1`: a list, count or total that rests on searches alone is answered only after every email was read for it (costs more, no gain measured) |
| `PSTV_ASK_NAMED` | `20` | before an answer stands, so many emails at most that name whom the question names are opened; `0`: none |
| `PSTV_ASK_NAMED_FIRST` | `1` | those emails are opened at the start already, when the question names somebody; `0`: only before the answer |
| `PSTV_ASK_READ_AGAIN` | `10` | a question for a list ("who got a job") in a small mailbox is answered by readers of several kinds, so many at once: they copy out what proves it for each person, the program checks that it stands there (about 6 to 7 cents and 16 to 24 seconds a list in one mailbox of 107 emails). `0`: the AI's own answer alone |
| `PSTV_ASK_SECOND_LOOK` | `1` | before an answer stands, one small request asks what in the opened emails makes a statement of it wrong (about $0.003); `0`: not asked |
| `PSTV_ASK_WHOLE` | `30000` | a mailbox whose every email fits in so many tokens is put before the AI whole at its first lookup (paid plan; about 2 cents a question for a full 25,000); `0`: always searched |
| `PSTV_FILES_DATA_ONLY` | `1` | a downloaded file holds the data alone: the tables, or the words of an answer with none; `0`: also the question, all the words, the notes and the sources |
| `PSTV_ASK_REST` | `16` | before a list, or an answer that goes back for more, stands, so many emails at most that a search showed and nobody opened are opened (some 700 tokens); `0`: none |
| `PSTV_ASK_RECORDS` | `1` | an amount, date or payment status that the opened emails give to another person or matter is sent back once, and said under the answer if it stays (no AI in the check); `0`: off |
| `PSTV_ASK_SAY_SEARCHED` | `1` | under a list, count or total that rests on searches: how many emails were opened, and that one may be missing (one small request); `0`: not said |
| `PSTV_ASK_CODE` | none | if set, people must type this code once per browser session to use Ask (recommended on public sites) |
| `PSTV_AI_PROVIDER` | groq | the AI service; only `groq` works in this version (anything else switches Ask off) |
| `PSTV_GROQ_MODEL` | openai/gpt-oss-120b | the Groq model (`openai/gpt-oss-20b` also works; Qwen models are not supported) |
| `PSTV_GROQ_BASE_URL` | https://api.groq.com/openai/v1 | Groq's address; must start with `https://` or Ask stays off |
| `PSTV_GROQ_TOKENS_PER_MINUTE` | 8000 | per-minute token limit used until Groq states its own (in its first answer); if set, Ask never uses more than this |
| `PSTV_GROQ_REQUESTS_PER_DAY` | 1000 | daily request limit used until Groq states its own (rolling 24 hours); if set, a cap like the one above |
| `PSTV_GROQ_TOKENS_PER_DAY` | 200000 | daily token limit (rolling 24 hours). Groq states none: this one applies on the free plan, and on the paid plan only if you set it (a spending cap) |
| `PSTV_AI_MAX_REQUEST_TOKENS` | 6500 | largest single AI request (text sent plus the longest answer allowed); at most the per-minute limit. On a paid Groq plan up to 16000 unless set (a written answer looked up by the AI: 48000) |
| `PSTV_AI_MAX_OUTPUT_TOKENS` | 2500 | longest answer allowed when reading emails; on a paid Groq plan 4000 unless set |
| `PSTV_AI_TIMEOUT_SECONDS` | 60 | how long to wait for one AI answer |
| `PSTV_ASK_MAX_UNITS` | 400 | most conversations one question reads ("read more" raises it) |
| `PSTV_ASK_PERSON_MAX_UNITS` | 40 | the same, for questions about one person |
| `PSTV_ASK_WAVE` | 30 | conversations prepared for reading at a time |
| `PSTV_ASK_UNITS_PER_CALL` | 3 | conversations (or parts) per AI request (1 to 5); on a paid Groq plan 8 unless set |
| `PSTV_ASK_DATA_TOKENS` | 2600 | email text per AI request; on a paid Groq plan 7000 unless set (the same emails in fewer requests, so the instructions are sent less often) |
| `PSTV_ASK_AGENT` | 1 | 1: a question answered in words is looked up by the AI itself, step by step (it searches, counts and reads the emails and files, then writes the answer in the shape the question needs, each fact linked to its email and checked by the program). How many emails (per month, sender or domain, also "as a table") is counted this way, exactly; how many placements, candidates, submissions or requirements is a table, whose rows are counted. A message typed after such an answer that leans on it ("put it in a table", "and their rates?") is looked up again with that answer; its Excel and CSV files hold the answer itself with its numbered sources. 0: the most relevant conversations are read in one request instead. In depth always reads every conversation |
| `PSTV_ASK_UNIT_TOKENS` | 1300 | longer conversations are cut into parts of this size |
| `PSTV_ASK_RESUME_TOKENS` | 700 | longest resume sent in full |
| `PSTV_ASK_MAX_ASKS_PER_SESSION` | 100 | questions kept per open mailbox |
| `PSTV_ASK_MIN_MINUTES` | 5 | no new question this close to a mailbox's 12-hour deletion |
| `PSTV_AI_QUEUE_MAX` | 30 | questions that can wait for the AI at once |
| `PSTV_ASK_USER_SHARE` | 0.4 | office site: the largest share of the day's AI allowance one browser, or one network address, may use over 24 hours (1 = no limit) |
| `PSTV_AI_SLICE_SECONDS` | 300 | when others are waiting, a question takes turns after this long |
| `PSTV_AI_CONCURRENCY` | 3 | reading calls one question sends at once on a paid Groq plan (1 to 6); the free plan always sends one at a time |
| `PSTV_COLLECT_AUTO_TOKENS` | 400000 | tokens (sent and written) one "every record of a kind" collection may use without asking; past it the best-ranked sources are read, the rest are counted with their cost, and "continue" reads them |
| `PSTV_ASK_OFFER_USD` | 1.0 | a list that left emails unread offers to read them (Continue) only up to this cost |
| `PSTV_COLLECT_BATCH_TOKENS` | 6000 | email text per AI request of such a collection |
| `PSTV_COLLECT_PARALLEL` | 4 | its requests out at once (1 to 8), when the question's AI calls can be sent together |
| `PSTV_PREINDEX_EARLY` | 1 | prepare a mailbox for Ask as soon as it is read (0, or when an Ask access code is set = when Ask is first opened) |
| `PSTV_PREINDEX_PARALLEL` | 1 | mailboxes prepared for Ask at the same time (never ahead of a file being read) |
| `PSTV_PREINDEX_WORKERS` | 0 | processes that read attachment text while preparing (0 = one less than the CPUs, 4 at most) |
| `PSTV_DOC_SECONDS` | 20 | time allowed to read one attachment |
| `PSTV_DOC_MEMORY_GB` | 1 | memory limit for reading one attachment (Linux only) |
| `PSTV_PREINDEX_PDF_PAGES` | 6 | pages first read from each PDF (up to 60 for a PDF that is not a resume) |
| `PSTV_ASK_DEBUG` | 0 | 1 shows error details from Ask in the console (desktop app only; never on a server) |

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

Tests use made-up mailboxes only, and none of them can reach Groq. One live check (`-m live`) sends three tiny
requests to Groq and runs only when `GROQ_API_KEY` is set.
