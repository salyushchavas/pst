"""The computer's own "Open file" window, for local mode.

Runs as a separate short-lived program (PowerShell on Windows, AppleScript on macOS,
zenity/kdialog on Linux, Tk as a fallback) so it never blocks or crashes the web server.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

PROMPT = "Choose an Outlook data file (.pst or .ost)"
TIMEOUT = 15 * 60

_TK = r"""
import sys, tkinter
from tkinter import filedialog
root = tkinter.Tk(); root.withdraw()
try: root.attributes("-topmost", True)
except Exception: pass
p = filedialog.askopenfilename(title=sys.argv[1], filetypes=[("Outlook data files", "*.pst *.ost"), ("All files", "*")])
print(p or "", end="")
"""

_PS = r"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Title = '%s'
$d.Filter = 'Outlook data files (*.pst;*.ost)|*.pst;*.ost|All files (*.*)|*.*'
$d.Multiselect = $false
if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.FileName) }
""" % PROMPT


class PickerUnavailable(Exception):
    pass


def _run(cmd: list[str]) -> tuple[int, str]:
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    r = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, **kwargs)
    out = r.stdout.decode("utf-8", "replace").strip()
    return r.returncode, out


def choose_file() -> str | None:
    """Show the window and return the chosen path, or None if the person cancelled."""
    if sys.platform == "win32":
        exe = shutil.which("powershell") or shutil.which("pwsh")
        if exe:
            _, out = _run([exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", _PS])
            return out or None
    elif sys.platform == "darwin":
        script = (f'set f to choose file with prompt "{PROMPT}"\n'
                  'return POSIX path of f')
        code, out = _run(["osascript", "-e", script])
        if code == 0:
            return out or None
        return None  # cancelled (osascript exits with an error on Cancel)
    else:
        if shutil.which("zenity"):
            code, out = _run(["zenity", "--file-selection", f"--title={PROMPT}",
                              "--file-filter=Outlook data files | *.pst *.ost *.PST *.OST", "--file-filter=All files | *"])
            return out if code == 0 and out else None
        if shutil.which("kdialog"):
            code, out = _run(["kdialog", "--getopenfilename", ".", "*.pst *.ost *.PST *.OST|Outlook data files"])
            return out if code == 0 and out else None
    if not getattr(sys, "frozen", False):
        try:
            code, out = _run([sys.executable, "-c", _TK, PROMPT])
            if code == 0:
                return out or None
        except (OSError, subprocess.SubprocessError):
            pass
    raise PickerUnavailable("The file chooser could not be shown on this computer.")
