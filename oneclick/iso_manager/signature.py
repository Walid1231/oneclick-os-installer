"""
signature.py - Check that a checksum list was signed by the distro's official key.

Why bother? The SHA-256 check proves "the ISO matches this checksum list".
The signature proves "this checksum list was written by Ubuntu/Fedora/...".
Without it, someone who can change the ISO on a mirror could change the
checksum list next to it too, and the SHA-256 check would happily pass.

We use GnuPG (the "gpg" program), the standard OpenPGP tool:
  - Linux: usually already installed.
  - Windows: install Gpg4win (gpg4win.org). Without it, the app still checks
    SHA-256 but tells you the signature was NOT checked.

Safety details:
  - gpg runs with --homedir set to a brand-new temporary folder, so your
    own keyring (if you have one) is never touched, and the folder is
    deleted afterwards.
  - Only keys whose fingerprint is listed in catalog.json are accepted. A key
    downloaded from anywhere is useless to an attacker unless its fingerprint
    matches one we already know.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..utils.safe_run import CommandFailed, ReadOnlyViolation, run_allowed


@dataclass
class SignatureResult:
    status: str                         # "valid", "invalid" or "skipped"
    detail: str                         # explanation for the user
    fingerprint: Optional[str] = None   # which official key signed it (when valid)
    signed_text: Optional[str] = None   # clearsigned files: the verified content only


def find_gpg() -> Optional[str]:
    """Path of the gpg program, or None if GnuPG is not installed."""
    return shutil.which("gpg") or shutil.which("gpg2")


def _clean_fpr(fpr: str) -> str:
    """'8439 38DF ...' -> '843938DF...' (no spaces, upper case)."""
    return fpr.replace(" ", "").upper()


def verify_signature(signature: bytes, fingerprints: list[str], keys: list[bytes],
                     data: Optional[bytes] = None) -> SignatureResult:
    """
    signature    - the signature file (detached), or the whole clearsigned file
    data         - the checksum list, for detached signatures; None for clearsigned
    fingerprints - the official key fingerprints from catalog.json
    keys         - the public key files we downloaded (any source; fingerprints are checked)
    """
    gpg = find_gpg()
    if gpg is None:
        return SignatureResult("skipped", "GnuPG is not installed, so the signature was not checked. "
                                          "On Windows, install Gpg4win to enable this extra check.")
    allowed = {_clean_fpr(f) for f in fingerprints}
    if not keys:
        return SignatureResult("skipped", "The official signing key could not be downloaded.")

    with tempfile.TemporaryDirectory(prefix="oneclick-gpg-") as home_name:
        home = Path(home_name)
        os.chmod(home, 0o700)                 # gpg refuses folders other users can read
        # Empty config files stop GnuPG 2.4 from starting extra background services here.
        (home / "common.conf").write_text("")
        (home / "gpg.conf").write_text("")
        base = [gpg, "--homedir", str(home), "--batch", "--no-tty", "--no-autostart"]

        try:
            # 1) Import the public keys into the temporary keyring.
            key_file = home / "keys.asc"
            key_file.write_bytes(b"\n".join(keys))
            run_allowed(base + ["--import", str(key_file)], timeout=60)

            # 2) Verify. "--status-fd 1" makes gpg print machine-readable lines
            #    such as "[GNUPG:] VALIDSIG <fingerprint> ..." on stdout.
            sig_file = home / "signature"
            sig_file.write_bytes(signature)
            if data is not None:              # detached: signature + separate data file
                data_file = home / "data"
                data_file.write_bytes(data)
                result = run_allowed(base + ["--status-fd", "1", "--verify",
                                             str(sig_file), str(data_file)], timeout=60)
                out_file = None
            else:                             # clearsigned: gpg writes the verified text out
                out_file = home / "verified.txt"
                result = run_allowed(base + ["--status-fd", "1", "--output", str(out_file),
                                             "--decrypt", str(sig_file)], timeout=60)
        except (CommandFailed, ReadOnlyViolation) as exc:
            return SignatureResult("skipped", f"GnuPG could not run: {exc}")

        status_lines = [l for l in result.stdout.splitlines() if l.startswith("[GNUPG:] ")]
        for line in status_lines:
            parts = line.split()
            if parts[1] == "VALIDSIG":
                # parts[2] = key that signed, last part = its primary key
                signer, primary = parts[2].upper(), parts[-1].upper()
                if signer in allowed or primary in allowed:
                    text = None
                    if out_file is not None and out_file.exists():
                        text = out_file.read_text(encoding="utf-8", errors="replace")
                    return SignatureResult("valid", "Signed by the official key.", primary, text)
                return SignatureResult("invalid", f"Signed by key {primary}, which is NOT an official key.")
        codes = {l.split()[1] for l in status_lines}
        if "BADSIG" in codes:
            return SignatureResult("invalid", "BAD signature: the checksum list was changed after signing.")
        if "NO_PUBKEY" in codes or "ERRSIG" in codes:
            return SignatureResult("invalid", "The checksum list is not signed by any of the official keys.")
        return SignatureResult("invalid", "No valid signature found (gpg: "
                                          + (result.stderr.strip().splitlines() or ["no output"])[-1] + ")")
