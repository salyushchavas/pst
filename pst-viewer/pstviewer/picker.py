"""The computer's own "Open file" window, for local mode.

Runs as a separate short-lived program (PowerShell on Windows, AppleScript on macOS,
zenity/kdialog on Linux, Tk as a fallback) so it never blocks or crashes the web server.
"""

from __future__ import annotations

import base64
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

# The chosen path is printed as Base64 of its UTF-8 bytes, so names with accents survive any console code page.
_PS = r"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Title = '%s'
$d.Filter = 'Outlook data files (*.pst;*.ost)|*.pst;*.ost|All files (*.*)|*.*'
$d.Multiselect = $false
if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
  [Console]::Out.Write([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($d.FileName)))
}
""" % PROMPT


class PickerUnavailable(Exception):
    pass


def _run(cmd: list[str]) -> tuple[int, str, str]:
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=TIMEOUT, **kwargs)
    except subprocess.TimeoutExpired:
        return 0, "", ""          # left open too long: treat as cancelled
    out = r.stdout.decode("utf-8", "replace").strip()
    err = r.stderr.decode("utf-8", "replace").strip()
    return r.returncode, out, err


def _ps_error(err: str) -> bool:
    """PowerShell may write harmless progress records to stderr (as CLIXML); only real errors count."""
    if not err:
        return False
    if err.lstrip().startswith("#< CLIXML"):
        return 'S="Error"' in err
    return True


def choose_file() -> str | None:
    """Show the window and return the chosen path, or None if the person cancelled.
    Raises PickerUnavailable when the window cannot be shown (for example a locked-down PowerShell)."""
    if sys.platform == "win32":
        exe = shutil.which("powershell") or shutil.which("pwsh")
        if exe:
            code, out, err = _run([exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", _PS])
            if code != 0 or (not out and _ps_error(err)):
                raise PickerUnavailable("The file chooser could not be shown on this computer.")
            if not out:
                return None
            try:
                return base64.b64decode(out, validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                raise PickerUnavailable("The file chooser returned something unexpected.") from None
    elif sys.platform == "darwin":
        script = (f'set f to choose file with prompt "{PROMPT}"\n'
                  'return POSIX path of f')
        code, out, err = _run(["osascript", "-e", script])
        if code == 0:
            return out or None
        if "-128" in err:          # the person clicked Cancel
            return None
        raise PickerUnavailable("The file chooser could not be shown on this computer.")
    else:
        if shutil.which("zenity"):
            code, out, _ = _run(["zenity", "--file-selection", f"--title={PROMPT}",
                                 "--file-filter=Outlook data files | *.pst *.ost *.PST *.OST", "--file-filter=All files | *"])
            if code == 0:
                return out or None
            if code in (1, 5):     # cancelled, or timed out
                return None
        elif shutil.which("kdialog"):
            code, out, _ = _run(["kdialog", "--getopenfilename", ".", "*.pst *.ost *.PST *.OST|Outlook data files"])
            if code == 0:
                return out or None
            if code == 1:
                return None
    if not getattr(sys, "frozen", False) and sys.platform != "win32":
        try:
            code, out, _ = _run([sys.executable, "-c", _TK, PROMPT])
            if code == 0:
                return out or None
        except (OSError, subprocess.SubprocessError):
            pass
    raise PickerUnavailable("The file chooser could not be shown on this computer.")
