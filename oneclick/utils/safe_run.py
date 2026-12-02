"""
safe_run.py - A "seatbelt" for running outside programs.

The detector needs help from system tools (lsblk on Linux, PowerShell on
Windows). Running outside programs is where danger lives: one wrong
command could wipe a disk. So EVERY command the detector runs goes
through run_readonly(), which refuses anything not on a short,
hand-checked list of read-only tools.

Two layers of protection:
  1. Only programs in ALLOWED_PROGRAMS may run at all.
  2. PowerShell scripts may only use "safe verbs" such as Get-* and
     ConvertTo-*. A script containing Format-Volume, Clear-Disk,
     Set-Partition, Remove-* ... is refused BEFORE it runs.
"""

from __future__ import annotations

import base64      # PowerShell's -EncodedCommand expects the script in Base64
import os          # to know which OS we are on (os.name == "nt" means Windows)
import re          # regular expressions, to find PowerShell commands inside a script
import shutil      # shutil.which() finds where a program is installed
import subprocess  # the standard way to run another program from Python

# ---------------------------------------------------------------------------
# Layer 1: the only programs the app is allowed to start.
# None of these can change a disk or a partition.
# ---------------------------------------------------------------------------
ALLOWED_PROGRAMS = {
    "lsblk",                # Linux: lists disks and partitions (read-only)
    "mokutil",              # Linux: "mokutil --sb-state" reports Secure Boot state
    "systemd-detect-virt",  # Linux: tells us if we are inside a virtual machine
    "powershell",           # Windows PowerShell 5.1 (comes with every Windows 10/11)
    "pwsh",                 # PowerShell 7 (optional, newer)
    "gpg",                  # GnuPG: checks signatures of checksum files (Stage 2). It is only
    "gpg2",                 #   ever run with --homedir pointing at a throw-away temp folder.
}

# ---------------------------------------------------------------------------
# Layer 2: PowerShell commands are named "Verb-Noun" (Get-Disk, Clear-Disk).
# The VERB tells you if a command reads or changes things. We allow only
# verbs that cannot change anything.
# ---------------------------------------------------------------------------
SAFE_POWERSHELL_VERBS = {
    "Get",        # Get-Disk, Get-Partition, Get-Volume ... read information
    "ConvertTo",  # ConvertTo-Json turns objects into text
    "Where",      # Where-Object filters a list
    "ForEach",    # ForEach-Object loops over a list
    "Select",     # Select-Object picks some fields
    "Sort",       # Sort-Object sorts a list
    "Measure",    # Measure-Object adds numbers up
}

# Pattern that finds "Verb-Noun" words, e.g. "Get-Disk" -> ("Get", "Disk").
# [A-Z][a-z]+ = a capitalised word like "Get";  [A-Z]\w+ = a word like "Disk".
_VERB_NOUN = re.compile(r"\b([A-Z][a-z]+)-([A-Z]\w+)\b")


class ReadOnlyViolation(Exception):
    """Raised when someone tries to run something that is not known to be read-only."""


class CommandFailed(Exception):
    """Raised when an allowed command runs but fails (missing tool, error, timeout)."""


def check_powershell_script(script: str) -> None:
    """Refuse a PowerShell script if it uses any verb outside the safe list."""
    # Find every Verb-Noun command in the script text.
    for verb, noun in _VERB_NOUN.findall(script):
        # If the verb is not one we trust, stop right here.
        if verb not in SAFE_POWERSHELL_VERBS:
            raise ReadOnlyViolation(
                f"PowerShell command '{verb}-{noun}' is not on the read-only list"
            )


def encode_powershell(script: str) -> str:
    """
    Pack a PowerShell script for the -EncodedCommand option.
    PowerShell wants the script as UTF-16LE bytes written in Base64. This
    avoids every quoting problem with multi-line scripts on the command line.
    """
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def _powershell_script_text(args: list[str]) -> str:
    """Collect the script text from the arguments, decoding -EncodedCommand if used."""
    parts = []
    for i, arg in enumerate(args[1:], start=1):
        # The argument after -EncodedCommand is Base64; unpack it so we can inspect it.
        if arg.lower() in ("-encodedcommand", "-enc", "-ec", "-e") and i + 1 < len(args):
            try:
                parts.append(base64.b64decode(args[i + 1]).decode("utf-16-le"))
            except (ValueError, UnicodeDecodeError) as exc:
                raise ReadOnlyViolation("encoded PowerShell script could not be inspected") from exc
        else:
            parts.append(arg)
    return " ".join(parts)


def run_readonly(args: list[str], timeout: int = 30) -> str:
    """
    Run a read-only command and return what it printed (stdout) as text.
    Raises CommandFailed if the program reports an error (non-zero exit code).

    args    - the command as a LIST, e.g. ["lsblk", "-J"]. Using a list
              (not one string) means no shell is involved, so nothing in
              the arguments can be misread as an extra command.
    timeout - give up after this many seconds so the app never hangs.
    """
    result = run_allowed(args, timeout=timeout)
    # A non-zero exit code means the program reported an error.
    if result.returncode != 0:
        # Keep the error short so it fits in a warning line.
        message = (result.stderr or result.stdout or "").strip().splitlines()
        first_line = message[0] if message else "no error text"
        raise CommandFailed(f"'{_program_name(args)}' exited with code {result.returncode}: {first_line}")
    # Some Windows tools put an invisible "BOM" mark at the start; remove it.
    return result.stdout.lstrip("\ufeff")


def _program_name(args: list[str]) -> str:
    """Just the program name: "C:\\...\\powershell.exe" -> "powershell"."""
    program = os.path.basename(args[0]).lower()
    return program[: -len(".exe")] if program.endswith(".exe") else program


def run_allowed(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
    """
    Same safety checks as run_readonly, but returns the whole result
    (exit code, stdout, stderr) instead of raising on a non-zero exit code.
    GnuPG needs this: it exits with 1 for a bad signature, and we still
    want to read its status lines to explain WHY.
    """
    # An empty command makes no sense; refuse it.
    if not args:
        raise ReadOnlyViolation("empty command")

    program = _program_name(args)

    # Layer 1: is the program on our allow-list?
    if program not in ALLOWED_PROGRAMS:
        raise ReadOnlyViolation(f"program '{program}' is not on the read-only list")

    # Layer 2: if it is PowerShell, inspect the script before running it.
    if program in ("powershell", "pwsh"):
        check_powershell_script(_powershell_script_text(args))

    # Make sure the program actually exists on this computer.
    if shutil.which(args[0]) is None:
        raise CommandFailed(f"'{args[0]}' is not installed or not on PATH")

    # On Windows, this flag stops a black console window flashing up
    # (useful later when the GUI calls the detector). 0 = no flags elsewhere.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    try:
        # Actually run the program.
        result = subprocess.run(
            args,                     # the command and its arguments
            capture_output=True,      # collect what it prints instead of showing it
            text=True,                # give us str, not bytes
            encoding="utf-8",         # read the output as UTF-8
            errors="replace",         # never crash on a strange character
            timeout=timeout,          # stop waiting after N seconds
            shell=False,              # NO shell: safer, no command injection
            creationflags=flags,      # hide console window on Windows
            check=False,              # the caller checks the exit code
        )
    except subprocess.TimeoutExpired as exc:
        # The program took too long.
        raise CommandFailed(f"'{program}' timed out after {timeout}s") from exc
    except OSError as exc:
        # The program could not be started at all.
        raise CommandFailed(f"could not start '{program}': {exc}") from exc

    return result  # the caller decides what the exit code means
