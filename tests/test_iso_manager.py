"""
test_iso_manager.py - Tests for Stage 2, with NO internet and NO real ISO.

A tiny local web server (127.0.0.1) serves a 3 MiB fake "ISO" made of
random bytes. The server can misbehave on purpose: drop the connection
halfway, ignore resume requests, answer 404 ... so we can test every
error path in a second, without downloading 5 GB.

Run:  python -m unittest tests.test_iso_manager -v
"""

import errno
import hashlib
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from oneclick.iso_manager import (ChecksumMismatch, DiskSpaceError, DownloadCancelled,
                                  IsoManager, NetworkError, NotFoundError, SignatureError,
                                  UnsafeLocationError, load_catalog)
from oneclick.iso_manager import downloader
from oneclick.iso_manager.catalog import parse_catalog
from oneclick.iso_manager.checksums import (extract_clearsigned_body, find_in_folder_listing,
                                            find_iso, parse_checksums, sha256_file)
from oneclick.iso_manager.downloader import check_safe_folder, download_file, make_session
from oneclick.iso_manager.signature import find_gpg, verify_signature
from oneclick.iso_manager.windows_iso import check_windows_iso, normalize_hash, read_iso_label

FAKE_ISO = os.urandom(3 * 1024 * 1024 + 123)          # 3 MiB of random bytes = our "ISO"
FAKE_SHA = hashlib.sha256(FAKE_ISO).hexdigest()
ISO_NAME = "testos-1.0-amd64.iso"


# ===========================================================================
# A small web server we fully control
# ===========================================================================

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):     # keep test output quiet
        pass

    def do_GET(self):
        srv = self.server
        srv.requests.append((self.path, self.headers.get("Range")))
        if self.path not in srv.files:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = srv.files[self.path]
        start = 0
        range_header = self.headers.get("Range")
        if range_header and not srv.ignore_range:
            start = int(re.match(r"bytes=(\d+)-", range_header).group(1))
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
        else:
            self.send_response(200)
        self.send_header("Content-Length", str(len(data) - start))
        self.send_header("ETag", '"v1"')
        self.end_headers()
        body = data[start:]
        if self.path == srv.drop_path and srv.drops_left > 0:
            srv.drops_left -= 1
            self.wfile.write(body[:srv.drop_after])      # send only part of the file...
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)   # ...then hang up, like a dropped Wi-Fi
            self.close_connection = True
            return
        self.wfile.write(body)


class FakeServer:
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.files = {}
        self.httpd.requests = []
        self.httpd.ignore_range = False
        self.httpd.drop_path = None
        self.httpd.drop_after = 0
        self.httpd.drops_left = 0
        self.httpd.handle_error = lambda request, address: None   # hang-ups are expected in tests
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def url(self, path):
        return self.base + path

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def offline_session():
    """A session that ignores proxy settings, so 127.0.0.1 is reached directly."""
    s = make_session()
    s.trust_env = False
    return s


def fake_catalog(base, signature=None):
    """A catalog with one fake distro served by our local server."""
    entry = {
        "name": "TestOS", "version": "1.0", "arch": "x86_64",
        "download_page": "https://example.org/", "base_url": base + "/os/",
        "checksum_file": "SHA256SUMS", "iso_pattern": r"testos-[\d.]+-amd64\.iso",
        "signature": signature or {"type": "none"},
    }
    return parse_catalog({"linux": {"testos": entry}, "windows": {}})


# ===========================================================================
# Tests
# ===========================================================================

class TestChecksums(unittest.TestCase):
    def test_sha256_matches_hashlib_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "x.bin")
            f.write_bytes(FAKE_ISO)
            updates = []
            self.assertEqual(sha256_file(f, progress=updates.append), FAKE_SHA)
            self.assertEqual(updates[-1].percent, 100.0)

    def test_parse_all_formats(self):
        a, b, c = "a" * 64, "B" * 64, "c" * 64
        text = (f"{a}  ubuntu-26.04.1-desktop-amd64.iso\n"
                f"{b} *linuxmint-22.3-cinnamon-64bit.iso\n"
                f"# comment line\nSHA256 (Fedora-Workstation-Live-45-1.6.x86_64.iso) = {c}\n"
                "garbage line\n")
        sums = parse_checksums(text)
        self.assertEqual(sums["ubuntu-26.04.1-desktop-amd64.iso"], a)
        self.assertEqual(sums["linuxmint-22.3-cinnamon-64bit.iso"], b.lower())
        self.assertEqual(sums["Fedora-Workstation-Live-45-1.6.x86_64.iso"], c)

    def test_find_iso_picks_newest_point_release(self):
        # The real Ubuntu list holds 26.04 AND 26.04.1 (found by the GitHub catalog check).
        sums = {"ubuntu-26.04-desktop-amd64.iso": "0" * 64,
                "ubuntu-26.04.1-desktop-amd64.iso": "1" * 64,
                "ubuntu-26.04.1-live-server-amd64.iso": "2" * 64}
        pattern = load_catalog().get("ubuntu").iso_pattern
        name, sha = find_iso(sums, pattern)
        self.assertEqual((name, sha), ("ubuntu-26.04.1-desktop-amd64.iso", "1" * 64))
        with self.assertRaisesRegex(Exception, "more specific"):
            find_iso(sums, r"ubuntu-26\.04(\.\d+)?-desktop-amd64\.iso")   # no version group
        with self.assertRaisesRegex(Exception, "update catalog.json"):
            find_iso(sums, r"ubuntu-28\.04.*")

    def test_clearsigned_ignores_text_outside_the_signature(self):
        signed = ("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"
                  f"SHA256 (good.iso) = {'a' * 64}\n"
                  "-----BEGIN PGP SIGNATURE-----\nxyz\n-----END PGP SIGNATURE-----\n"
                  f"SHA256 (evil.iso) = {'b' * 64}\n")   # added by an "attacker"
        sums = parse_checksums(extract_clearsigned_body(signed))
        self.assertEqual(list(sums), ["good.iso"])

    def test_folder_listing(self):
        html = ('<a href="Fedora-Workstation-45-1.6-x86_64-CHECKSUM">x</a>'
                '<a href="Fedora-Workstation-Live-45-1.6.x86_64.iso">y</a>')
        self.assertEqual(find_in_folder_listing(html, r"Fedora-Workstation-45-[0-9.]+-x86_64-CHECKSUM"),
                         "Fedora-Workstation-45-1.6-x86_64-CHECKSUM")


class TestDownloader(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        self.server.httpd.files["/os/" + ISO_NAME] = FAKE_ISO
        self.tmp = tempfile.TemporaryDirectory()
        self.dest = Path(self.tmp.name, ISO_NAME)
        self.url = self.server.url("/os/" + ISO_NAME)

    def tearDown(self):
        self.server.stop()
        self.tmp.cleanup()

    def download(self, **kw):
        kw.setdefault("session", offline_session())
        kw.setdefault("backoff", 0)
        return download_file(self.url, self.dest, **kw)

    def test_full_download_with_progress(self):
        updates = []
        self.download(progress=updates.append)
        self.assertEqual(self.dest.read_bytes(), FAKE_ISO)
        bars = [u for u in updates if u.phase == "download"]
        self.assertEqual(bars[-1].percent, 100.0)
        self.assertFalse(Path(str(self.dest) + ".part").exists())

    def test_resume_after_dropped_connection(self):
        srv = self.server.httpd
        # Drop after 2.5 MB: the downloader has written two 1 MiB pieces by then.
        srv.drop_path, srv.drop_after, srv.drops_left = "/os/" + ISO_NAME, 2_500_000, 1
        self.download(retries=2)
        self.assertEqual(self.dest.read_bytes(), FAKE_ISO)
        ranges = [r for p, r in srv.requests if p.endswith(ISO_NAME)]
        self.assertIsNone(ranges[0])                       # first request: whole file
        self.assertTrue(ranges[1].startswith("bytes="))   # second request: resume
        self.assertGreater(int(ranges[1][6:-1]), 0)

    def test_server_that_ignores_resume_starts_over_correctly(self):
        srv = self.server.httpd
        srv.ignore_range = True
        srv.drop_path, srv.drop_after, srv.drops_left = "/os/" + ISO_NAME, 1_000_000, 1
        self.download(retries=2)
        self.assertEqual(self.dest.read_bytes(), FAKE_ISO)

    def test_404_gives_clear_message(self):
        self.url = self.server.url("/os/gone.iso")
        with self.assertRaisesRegex(NotFoundError, "catalog.json"):
            self.download()

    def test_no_internet(self):
        with socket.socket() as s:                         # find a port nobody listens on
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{dead_port}/x.iso"
        with self.assertRaisesRegex(NetworkError, "internet connection"):
            self.download(retries=1)

    def test_not_enough_free_space_is_detected_before_downloading(self):
        fake_usage = shutil._ntuple_diskusage(10**9, 10**9 - 1000, 1000)   # only 1000 bytes free
        with mock.patch("shutil.disk_usage", return_value=fake_usage):
            with self.assertRaisesRegex(DiskSpaceError, "Not enough free space"):
                self.download()
        part = Path(str(self.dest) + ".part")
        self.assertTrue(not part.exists() or part.stat().st_size == 0)

    def test_disk_full_while_writing(self):
        def full(f, chunk):
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(downloader, "_write", side_effect=full):
            with self.assertRaisesRegex(DiskSpaceError, "became full"):
                self.download()

    def test_cancel_keeps_partial_file_and_resume_works(self):
        cancel = threading.Event()

        def press_cancel(p):
            if p.phase == "download" and p.done_bytes > 0:
                cancel.set()
        with mock.patch("oneclick.iso_manager.progress.ProgressTracker.WINDOW_SECONDS", 5):
            with self.assertRaises(DownloadCancelled):
                self.download(progress=press_cancel, cancel=cancel)
        part = Path(str(self.dest) + ".part")
        self.assertGreater(part.stat().st_size, 0)
        self.download()                                    # second run continues and finishes
        self.assertEqual(self.dest.read_bytes(), FAKE_ISO)

    def test_unsafe_folders_are_refused(self):
        for bad in ("/", "/dev/sda", "/etc", "/usr/share"):
            with self.assertRaises(UnsafeLocationError):
                check_safe_folder(Path(bad))
        check_safe_folder(Path(self.tmp.name))             # a normal temp folder is fine


class TestManager(unittest.TestCase):
    def setUp(self):
        self.server = FakeServer()
        srv = self.server.httpd
        srv.files["/os/" + ISO_NAME] = FAKE_ISO
        srv.files["/os/SHA256SUMS"] = f"{FAKE_SHA}  {ISO_NAME}\n".encode()
        self.tmp = tempfile.TemporaryDirectory()
        self.manager = IsoManager(cache_dir=Path(self.tmp.name), catalog=fake_catalog(self.server.base),
                                  session=offline_session(), backoff=0, retries=0)

    def tearDown(self):
        self.server.stop()
        self.tmp.cleanup()

    def iso_downloads(self):
        return sum(1 for p, _ in self.server.httpd.requests if p.endswith(ISO_NAME))

    def test_download_verify_and_cache(self):
        first = self.manager.get_iso("testos")
        self.assertEqual(first.sha256, FAKE_SHA)
        self.assertFalse(first.from_cache)
        self.assertTrue(Path(str(first.path) + ".verified.json").exists())
        second = self.manager.get_iso("testos")            # same ISO again
        self.assertTrue(second.from_cache)
        self.assertEqual(self.iso_downloads(), 1)          # NOT downloaded twice
        self.assertEqual(len(self.manager.list_cached()), 1)

    def test_mismatch_is_quarantined(self):
        self.server.httpd.files["/os/SHA256SUMS"] = f"{'0' * 64}  {ISO_NAME}\n".encode()
        with self.assertRaisesRegex(ChecksumMismatch, "DO NOT USE") as ctx:
            self.manager.get_iso("testos")
        self.assertFalse(Path(self.tmp.name, "testos", ISO_NAME).exists())
        self.assertTrue(ctx.exception.quarantine_path.name.endswith(".DO-NOT-USE"))
        self.assertTrue(ctx.exception.quarantine_path.exists())

    def test_damaged_cached_copy_is_replaced(self):
        result = self.manager.get_iso("testos")
        with open(result.path, "r+b") as f:                # flip one byte = "damaged" file
            f.write(b"\x00" if FAKE_ISO[0] != 0 else b"\x01")
        again = self.manager.get_iso("testos")
        self.assertEqual(again.path.read_bytes(), FAKE_ISO)
        self.assertEqual(self.iso_downloads(), 2)
        self.assertEqual(len(list(Path(self.tmp.name, "quarantine").glob("*.DO-NOT-USE"))), 1)

    def test_offline_uses_hash_saved_earlier(self):
        self.manager.get_iso("testos")
        self.server.stop()                                 # "the internet is gone"
        result = self.manager.get_iso("testos")
        self.assertTrue(result.offline and result.from_cache)

    def test_signature_required_but_impossible(self):
        manager = IsoManager(cache_dir=Path(self.tmp.name), session=offline_session(), retries=0,
                             catalog=fake_catalog(self.server.base, {
                                 "type": "detached", "file": "SHA256SUMS.gpg",
                                 "fingerprints": ["A" * 40], "key_urls": []}),
                             require_signature=True)
        self.server.httpd.files["/os/SHA256SUMS.gpg"] = b"not a signature"
        with self.assertRaises(SignatureError):
            manager.get_iso("testos")
        self.assertEqual(self.iso_downloads(), 0)          # stopped BEFORE the big download


class TestCatalog(unittest.TestCase):
    def test_real_catalog_is_valid(self):
        catalog = load_catalog()
        self.assertEqual(set(catalog.linux), {"ubuntu", "fedora", "debian", "mint"})
        for e in catalog.linux.values():
            self.assertTrue(e.base_url.startswith("https://"), e.id)
            self.assertEqual(e.arch, "x86_64")
            self.assertTrue(e.fingerprints, e.id)
        self.assertIn("windows11", catalog.windows)

    def test_http_links_are_rejected(self):
        with self.assertRaisesRegex(Exception, "https"):
            parse_catalog({"linux": {"x": {
                "name": "X", "version": "1", "arch": "x86_64", "download_page": "http://x.org/",
                "base_url": "http://x.org/", "checksum_file": "S", "iso_pattern": "x"}}})


class TestWindowsIso(unittest.TestCase):
    def make_iso(self, folder):
        sector = bytearray(2048)
        sector[0:6] = b"\x01CD001"
        sector[40:72] = b"CCCOMA_X64FRE_EN-US_DV9".ljust(32)
        path = Path(folder, "Win11.iso")
        path.write_bytes(bytes(16 * 2048) + bytes(sector) + os.urandom(4096))
        return path

    def test_match_and_no_match(self):
        with tempfile.TemporaryDirectory() as d:
            iso = self.make_iso(d)
            real = hashlib.sha256(iso.read_bytes()).hexdigest()
            spaced_upper = " ".join(real[i:i + 8] for i in range(0, 64, 8)).upper()
            ok = check_windows_iso(iso, spaced_upper)
            self.assertTrue(ok.matches)
            self.assertEqual(ok.volume_label, "CCCOMA_X64FRE_EN-US_DV9")
            self.assertFalse(check_windows_iso(iso, "f" * 64).matches)
            self.assertIsNone(check_windows_iso(iso).matches)

    def test_bad_hash_text(self):
        with self.assertRaises(ValueError):
            normalize_hash("not-a-hash")

    def test_label_of_non_iso(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "x.iso")
            p.write_bytes(os.urandom(50_000))
            self.assertIsNone(read_iso_label(p))


@unittest.skipIf(find_gpg() is None or platform.system() == "Windows",
                 "needs GnuPG (Linux); Windows + Gpg4win is tested separately")
class TestGpgSignatures(unittest.TestCase):
    """Make a throw-away 'distro key', sign a checksum list, and check our verifier."""

    @classmethod
    def setUpClass(cls):
        cls.home = tempfile.mkdtemp(prefix="test-gpg-")
        os.chmod(cls.home, 0o700)
        cls.gpg = [find_gpg(), "--homedir", cls.home, "--batch", "--pinentry-mode", "loopback",
                   "--passphrase", ""]
        subprocess.run(cls.gpg + ["--quick-gen-key", "TestOS Signing <sign@testos.example>",
                                  "ed25519", "sign", "never"], check=True, capture_output=True)
        out = subprocess.run(cls.gpg + ["--with-colons", "--list-keys"], check=True,
                             capture_output=True, text=True).stdout
        cls.fpr = next(l.split(":")[9] for l in out.splitlines() if l.startswith("fpr"))
        cls.pubkey = subprocess.run(cls.gpg + ["--armor", "--export", cls.fpr], check=True,
                                    capture_output=True).stdout
        cls.sums = f"{FAKE_SHA}  {ISO_NAME}\n".encode()
        cls.detached = subprocess.run(cls.gpg + ["--armor", "--detach-sign"], input=cls.sums,
                                      check=True, capture_output=True).stdout
        cls.clearsigned = subprocess.run(cls.gpg + ["--clearsign"], input=cls.sums,
                                         check=True, capture_output=True).stdout

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--homedir", cls.home, "--kill", "all"], capture_output=True)
        shutil.rmtree(cls.home, ignore_errors=True)

    def test_valid_detached(self):
        r = verify_signature(self.detached, [self.fpr], [self.pubkey], data=self.sums)
        self.assertEqual(r.status, "valid", r.detail)
        self.assertEqual(r.fingerprint, self.fpr)

    def test_tampered_list_is_rejected(self):
        evil = self.sums.replace(FAKE_SHA[:8].encode(), b"00000000")
        r = verify_signature(self.detached, [self.fpr], [self.pubkey], data=evil)
        self.assertEqual(r.status, "invalid")

    def test_unknown_key_is_rejected(self):
        r = verify_signature(self.detached, ["A" * 40], [self.pubkey], data=self.sums)
        self.assertEqual(r.status, "invalid")

    def test_clearsigned_returns_only_signed_text(self):
        r = verify_signature(self.clearsigned + b"\nextra unsigned line\n", [self.fpr], [self.pubkey])
        self.assertEqual(r.status, "valid", r.detail)
        self.assertNotIn("extra unsigned", r.signed_text)
        self.assertIn(ISO_NAME, r.signed_text)

    def test_full_flow_with_signature(self):
        server = FakeServer()
        try:
            srv = server.httpd
            srv.files.update({"/os/" + ISO_NAME: FAKE_ISO, "/os/SHA256SUMS": self.sums,
                              "/os/SHA256SUMS.gpg": self.detached, "/key.asc": self.pubkey})
            with tempfile.TemporaryDirectory() as d:
                manager = IsoManager(cache_dir=Path(d), session=offline_session(), retries=0,
                                     require_signature=True,
                                     catalog=fake_catalog(server.base, {
                                         "type": "detached", "file": "SHA256SUMS.gpg",
                                         "fingerprints": [self.fpr],
                                         "key_urls": [server.url("/key.asc")]}))
                result = manager.get_iso("testos")
                self.assertEqual(result.signature.status, "valid")
                # Now an attacker swaps BOTH the ISO and the checksum list on the mirror:
                srv.files["/os/SHA256SUMS"] = f"{'e' * 64}  {ISO_NAME}\n".encode()
                with self.assertRaisesRegex(SignatureError, "tampered"):
                    manager.get_iso("testos")
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
