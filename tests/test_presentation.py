"""Offline, structural, factual, SVG, and headless-Chrome E2E tests for presentation/."""

from __future__ import annotations

import base64
import functools
import hashlib
import html.parser
import http.server
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
PRESENTATION_DIR = REPO_ROOT / "presentation"
INDEX_HTML = PRESENTATION_DIR / "index.html"
THEME_CSS = PRESENTATION_DIR / "css" / "theme.css"
SERVE_SH = PRESENTATION_DIR / "serve.sh"
README_MD = PRESENTATION_DIR / "README.md"
VENDOR_REVEAL_DIR = PRESENTATION_DIR / "vendor" / "reveal.js"

CHROME_BIN = shutil.which("google-chrome") or (
    "/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None
)


class DeckParser(html.parser.HTMLParser):
    """Extracts top-level <section> slides, <aside class='notes'>, <svg>, and .media-placeholder."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_body = False
        self.stylesheets: list[str] = []
        self.scripts: list[str] = []
        self.inline_scripts: list[str] = []
        self.local_refs: list[str] = []
        self.module_scripts: list[str] = []

        self._in_script = False
        self._current_script_buf: list[str] = []

        self._slides_div_depth: int | None = None
        self._div_depth = 0

        self.slides: list[dict] = []
        self._section_depth = 0
        self._current_slide: dict | None = None

        self._in_notes = False
        self._notes_depth = 0
        self._notes_buf: list[str] = []

        self.placeholders: list[dict] = []
        self._placeholder_depth = 0
        self._current_placeholder_buf: list[str] = []

    @staticmethod
    def _attrs_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {k.lower(): (v or "") for k, v in attrs}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        ad = self._attrs_dict(attrs)

        if t == "head":
            self.in_head = True
        elif t == "body":
            self.in_body = True

        if t == "link":
            href = ad.get("href", "")
            if "stylesheet" in ad.get("rel", "").lower().split():
                self.stylesheets.append(href)
            if href and not href.startswith(("data:", "#")):
                self.local_refs.append(href)

        if t == "script":
            src = ad.get("src", "")
            stype = ad.get("type", "").lower()
            if stype == "module":
                self.module_scripts.append(src or "<inline>")
            if src:
                self.scripts.append(src)
                if not src.startswith(("data:", "#")):
                    self.local_refs.append(src)
            else:
                self._in_script = True
                self._current_script_buf = []

        if t in ("img", "video", "source", "audio") and ad.get("src"):
            src = ad["src"]
            if not src.startswith(("data:", "#")):
                self.local_refs.append(src)

        if t == "div":
            self._div_depth += 1
            classes = ad.get("class", "").split()
            if self._slides_div_depth is None and "slides" in classes:
                self._slides_div_depth = self._div_depth
            if "media-placeholder" in classes:
                if self._placeholder_depth == 0:
                    self._current_placeholder_buf = []
                self._placeholder_depth += 1
            elif self._placeholder_depth > 0:
                self._placeholder_depth += 1

        if t == "section" and self._slides_div_depth is not None:
            if self._section_depth == 0:
                self._current_slide = {"id": ad.get("id", ""), "notes": [], "text": []}
            self._section_depth += 1

        if t == "aside" and self._current_slide is not None:
            classes = ad.get("class", "").split()
            if "notes" in classes and not self._in_notes:
                self._in_notes = True
                self._notes_depth = 1
                self._notes_buf = []
            elif self._in_notes:
                self._notes_depth += 1
        elif t == "aside" and self._in_notes:
            self._notes_depth += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "head":
            self.in_head = False
        elif t == "body":
            self.in_body = False

        if t == "script" and self._in_script:
            self.inline_scripts.append("".join(self._current_script_buf))
            self._in_script = False
            self._current_script_buf = []

        if t == "aside" and self._in_notes:
            self._notes_depth -= 1
            if self._notes_depth == 0:
                self._in_notes = False
                if self._current_slide is not None:
                    self._current_slide["notes"].append("".join(self._notes_buf).strip())
                self._notes_buf = []

        if t == "section" and self._section_depth > 0:
            self._section_depth -= 1
            if self._section_depth == 0 and self._current_slide is not None:
                self.slides.append(self._current_slide)
                self._current_slide = None

        if t == "div":
            if self._placeholder_depth > 0:
                self._placeholder_depth -= 1
                if self._placeholder_depth == 0:
                    self.placeholders.append(
                        {"text": " ".join("".join(self._current_placeholder_buf).split())}
                    )
                    self._current_placeholder_buf = []
            if self._slides_div_depth is not None and self._div_depth == self._slides_div_depth:
                self._slides_div_depth = None
            if self._div_depth > 0:
                self._div_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._current_script_buf.append(data)
        if self._in_notes:
            self._notes_buf.append(data)
        elif self._current_slide is not None:
            self._current_slide["text"].append(data)
        if self._placeholder_depth > 0:
            self._current_placeholder_buf.append(data)


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class SimpleCDP:
    """Minimal stdlib Chrome DevTools Protocol WebSocket client."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        m = re.match(r"^ws://([^:/]+):(\d+)(/.*)$", ws_url)
        if not m:
            raise ValueError(f"Unexpected CDP ws_url: {ws_url}")
        host, port_str, path = m.groups()
        self.sock = socket.create_connection((host, int(port_str)), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port_str}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("CDP WebSocket handshake closed prematurely")
            buf += chunk

        header_bytes, rest = buf.split(b"\r\n\r\n", 1)
        status_line = header_bytes.split(b"\r\n", 1)[0]
        if b" 101 " not in status_line:
            raise ConnectionError(f"CDP handshake failed: {status_line!r}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.encode("ascii") not in header_bytes:
            raise ConnectionError("Invalid Sec-WebSocket-Accept from Chrome")

        self._rx_buf = bytearray(rest)
        self._msg_id = 0
        self.events: list[dict] = []

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def _recv_exact(self, n: int) -> bytes:
        while len(self._rx_buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("CDP WebSocket closed while reading")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | opcode])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> dict:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._recv_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._recv_exact(8))
            mask_key = self._recv_exact(4) if masked else b""
            data = self._recv_exact(length)
            if masked:
                data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))

            if opcode == 0x8:
                raise ConnectionError("CDP WebSocket closed by Chrome")
            if opcode == 0x9:
                self._send_frame(data, opcode=0xA)
                continue
            if opcode == 0xA:
                continue

            fragments.append(data)
            if fin:
                return json.loads(b"".join(fragments).decode("utf-8"))

    def call(self, method: str, params: dict | None = None) -> dict:
        self._msg_id += 1
        cid = self._msg_id
        msg = {"id": cid, "method": method, "params": params or {}}
        self._send_frame(json.dumps(msg).encode("utf-8"))
        while True:
            resp = self._recv_message()
            if "id" not in resp:
                self.events.append(resp)
                continue
            if resp["id"] == cid:
                if "error" in resp:
                    raise RuntimeError(f"CDP error on {method}: {resp['error']}")
                return resp.get("result", {})

    def drain_events(self, wait_s: float = 0.05) -> None:
        old_timeout = self.sock.gettimeout()
        self.sock.settimeout(wait_s)
        try:
            while True:
                msg = self._recv_message()
                if "id" not in msg:
                    self.events.append(msg)
        except (TimeoutError, socket.timeout):
            pass
        finally:
            self.sock.settimeout(old_timeout)

    def eval_js(self, expression: str):
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in res:
            raise AssertionError(f"JS exception during eval: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")


def _launch_chrome_cdp(tmpdir: Path) -> tuple[subprocess.Popen, SimpleCDP]:
    assert CHROME_BIN is not None
    cmd = [
        CHROME_BIN,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--remote-debugging-port=0",
        "--remote-allow-origins=*",
        f"--user-data-dir={tmpdir}",
        "--window-size=1280,720",
        "about:blank",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    cdp: SimpleCDP | None = None
    try:
        port_file = tmpdir / "DevToolsActivePort"
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if port_file.exists():
                lines = port_file.read_text(encoding="utf-8").splitlines()
                if lines and lines[0].isdigit():
                    port = int(lines[0])
                    break
            time.sleep(0.05)
        else:
            raise TimeoutError("Chrome did not write DevToolsActivePort within 10s")

        deadline = time.monotonic() + 10.0
        ws_url = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2.0) as r:
                    targets = json.loads(r.read().decode("utf-8"))
                pages = [t for t in targets if t.get("type") == "page" and "webSocketDebuggerUrl" in t]
                if pages:
                    ws_url = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.05)
        if not ws_url:
            raise TimeoutError("No CDP page target became available")

        cdp = SimpleCDP(ws_url)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cdp.call("Log.enable")
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": 1280, "height": 720, "deviceScaleFactor": 1, "mobile": False},
        )
        return proc, cdp
    except BaseException:
        _kill_chrome(proc, cdp)
        raise


def _kill_chrome(proc: subprocess.Popen, cdp: SimpleCDP | None) -> None:
    if cdp is not None:
        cdp.close()
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=3.0)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass


def _parse_timing_seconds(notes_text: str) -> int | None:
    primary = re.search(
        r"(?:тайминг|время|timing)\s*[:\-–—]?\s*(?:(\d+):(\d{2})|(?<!\.)(\d+)\s*(?:сек|с\b|s\b))",
        notes_text,
        flags=re.IGNORECASE,
    )
    m = primary
    if not m:
        m = re.search(
            r"(?:^|[\[\(])\s*(?:(\d+):(\d{2})|(?<!\.)(\d+)\s*(?:сек|с\b|s\b))\s*(?:[\]\)]|$)",
            notes_text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    if not m:
        return None
    if m.group(1) is not None and m.group(2) is not None:
        return int(m.group(1)) * 60 + int(m.group(2))
    return int(m.group(3))


def _assert_no_chrome_errors(cdp: SimpleCDP, context_label: str) -> None:
    cdp.drain_events(0.1)
    errors: list[str] = []
    for ev in cdp.events:
        method = ev.get("method")
        params = ev.get("params", {})
        if method == "Runtime.exceptionThrown":
            errors.append(f"Runtime.exceptionThrown: {params}")
        elif method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            errors.append(f"console.error: {params}")
        elif method == "Log.entryAdded" and params.get("entry", {}).get("level") == "error":
            errors.append(f"Log.error: {params['entry']}")
    assert not errors, f"Browser errors in {context_label}: {errors}"


# ==========================================================================
# Tests
# ==========================================================================


def test_vendored_reveal_assets_present() -> None:
    assert INDEX_HTML.is_file(), "presentation/index.html missing"
    assert THEME_CSS.is_file(), "presentation/css/theme.css missing"
    assert README_MD.is_file(), "presentation/README.md missing"
    assert SERVE_SH.is_file(), "presentation/serve.sh missing"
    assert os.access(SERVE_SH, os.X_OK), "presentation/serve.sh is not executable"

    required_files = [
        VENDOR_REVEAL_DIR / "LICENSE",
        VENDOR_REVEAL_DIR / "dist" / "reset.css",
        VENDOR_REVEAL_DIR / "dist" / "reveal.css",
        VENDOR_REVEAL_DIR / "dist" / "theme" / "black.css",
        VENDOR_REVEAL_DIR / "dist" / "plugin" / "highlight" / "monokai.css",
        VENDOR_REVEAL_DIR / "dist" / "reveal.js",
        VENDOR_REVEAL_DIR / "dist" / "plugin" / "notes.js",
        VENDOR_REVEAL_DIR / "dist" / "plugin" / "highlight.js",
    ]
    for path in required_files:
        assert path.is_file(), f"Missing vendored Reveal.js file: {path}"
        assert path.stat().st_size > 0, f"Empty vendored file: {path}"

    assert not (PRESENTATION_DIR / "node_modules").exists(), "node_modules must not exist"
    assert not (PRESENTATION_DIR / "package.json").exists(), "package.json must not exist"
    assert not list(PRESENTATION_DIR.glob("*.tgz")), "Leftover .tgz tarball must not exist"


def test_zero_external_urls_and_module_scripts() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    css_text = THEME_CSS.read_text(encoding="utf-8")

    # Strip legitimate XML namespace URLs before checking for external URLs.
    xmlns_re = re.compile(r"""xmlns(?::[a-zA-Z0-9_-]+)?=["']http://www\.w3\.org/[^"']+["']""")
    for label, content in [("index.html", html_text), ("theme.css", css_text)]:
        stripped = xmlns_re.sub("", content)
        assert not re.search(r"https?://", stripped), f"External http(s):// found in {label}"
        assert not re.search(
            r"""(?:src|href|url)\s*[=(]\s*["']?//""", stripped, flags=re.IGNORECASE
        ), f"Protocol-relative URL found in {label}"
        assert not re.search(
            r"fonts\.googleapis\.com|cdn\.|unpkg\.com|jsdelivr\.net",
            stripped,
            flags=re.IGNORECASE,
        ), f"CDN reference found in {label}"

    parser = DeckParser()
    parser.feed(html_text)
    assert not parser.module_scripts, f"type='module' scripts are forbidden: {parser.module_scripts}"
    assert not re.search(r"\.mjs\b", html_text), ".mjs references are forbidden for file:// compatibility"

    expected_css = [
        "vendor/reveal.js/dist/reset.css",
        "vendor/reveal.js/dist/reveal.css",
        "vendor/reveal.js/dist/theme/black.css",
        "vendor/reveal.js/dist/plugin/highlight/monokai.css",
        "css/theme.css",
    ]
    assert parser.stylesheets == expected_css, f"Stylesheet order mismatch: {parser.stylesheets}"

    expected_js = [
        "vendor/reveal.js/dist/reveal.js",
        "vendor/reveal.js/dist/plugin/notes.js",
        "vendor/reveal.js/dist/plugin/highlight.js",
    ]
    assert parser.scripts == expected_js, f"Script order mismatch: {parser.scripts}"

    init_blob = "\n".join(parser.inline_scripts)
    for token in [
        "Reveal.initialize",
        "width: 1280",
        "height: 720",
        "margin: 0.04",
        "hash: true",
        "RevealNotes",
        "RevealHighlight",
    ]:
        assert token in init_blob, f"Missing Reveal.initialize setting: {token}"
    assert re.search(r"slideNumber\s*:\s*['\"]c/t['\"]", init_blob), "slideNumber: 'c/t' missing"

    for ref in parser.local_refs:
        resolved = (PRESENTATION_DIR / ref).resolve()
        assert resolved.is_file(), f"Broken local asset reference in index.html: {ref}"

    for rel_vendor in [
        "dist/reset.css",
        "dist/reveal.css",
        "dist/theme/black.css",
        "dist/plugin/highlight/monokai.css",
        "dist/reveal.js",
        "dist/plugin/notes.js",
        "dist/plugin/highlight.js",
    ]:
        vtext = (VENDOR_REVEAL_DIR / rel_vendor).read_text(encoding="utf-8", errors="ignore")
        if rel_vendor.endswith(".css"):
            assert "@import" not in vtext, f"External @import in {rel_vendor}"
        assert not re.search(
            r"""(?:fetch|XMLHttpRequest)\s*\([^)]*https?://""", vtext
        ), f"Network fetch call in {rel_vendor}"


def test_thirteen_slides_russian_notes_and_timing() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    parser = DeckParser()
    parser.feed(html_text)

    assert len(parser.slides) == 13, f"Expected 13 top-level <section> slides, got {len(parser.slides)}"

    durations: list[int] = []
    for idx, slide in enumerate(parser.slides, start=1):
        notes_list = slide["notes"]
        assert len(notes_list) == 1, f"Slide {idx} must have exactly 1 <aside class='notes'>"
        notes = notes_list[0]
        assert len(notes.strip()) >= 30, f"Slide {idx} speaker notes too short"
        assert re.search(r"[А-Яа-яЁё]{3,}", notes), f"Slide {idx} notes must be in Russian"
        dur = _parse_timing_seconds(notes)
        assert dur is not None, f"Slide {idx} missing parseable timing tag in notes: {notes[:80]}"
        assert 15 <= dur <= 120, f"Slide {idx} timing {dur}s out of bounds [15, 120]"
        durations.append(dur)

    total_s = sum(durations)
    assert 540 <= total_s <= 660, f"Total speaking time {total_s}s not near 10:00 (540..660)"


def test_technical_ground_truth_tokens() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    required_tokens = [
        "420 × 360 мм",
        "420.0 × 360.0 мм",
        "34 мм",
        "34.0 мм",
        "80 шагов/мм",
        "80.0 шагов/мм",
        "I2C 0x20",
        "MCP23017 (0x20)",
        "GPIO 16",
        "GPIO 26",
        "GPIO 18",
        "Threads=1",
        "Hash=16",
        "Skill Level=3",
        "0.5 с",
        "move_knight_via_seams",
        "IRLZ44N",
        "1N4148",
        "V-156-1C25",
        "DRV8825",
        "TMC2209",
        "MCP23017",
        "MAX_STEPS_PER_WAVE_CHUNK = 2500",
        "2500 шагов",
        "0.25 с",
        "40.0 мм/с",
        "20.0 мм/с",
        "5 мкс",
        "12.5 кГц",
        "17.0 мм",
        "68.0 мм",
        "5.0 мм",
        "5 мс",
        "100 мкс",
    ]
    missing = [tok for tok in required_tokens if tok not in html_text]
    assert not missing, f"Missing required technical ground-truth tokens: {missing}"


def test_inline_svgs_valid_xml_viewbox_and_unique_ids() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    body_match = re.search(r"<body\b[^>]*>.*?</body>", html_text, flags=re.DOTALL)
    assert body_match is not None, "<body> missing in presentation/index.html"
    svgs = re.findall(r"<svg\b[^>]*>.*?</svg>", body_match.group(0), flags=re.DOTALL)
    assert len(svgs) == 7, f"Expected 7 inline <svg> diagrams, got {len(svgs)}"

    all_ids: list[str] = []
    vb_re = re.compile(
        r"^\s*(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s+(\d+(?:\.\d+)?)\s*$"
    )
    for idx, svg_src in enumerate(svgs, start=1):
        root = ET.fromstring(svg_src)
        vb = root.attrib.get("viewBox", "")
        m = vb_re.match(vb)
        assert m is not None, f"SVG #{idx} missing valid viewBox: {vb!r}"
        assert float(m.group(3)) > 0 and float(m.group(4)) > 0, f"SVG #{idx} viewBox size <= 0"
        par = root.attrib.get("preserveAspectRatio", "").strip()
        assert par, f"SVG #{idx} missing preserveAspectRatio"

        for elem in root.iter():
            eid = elem.attrib.get("id")
            if eid:
                all_ids.append(eid)

    assert len(all_ids) == len(set(all_ids)), f"Duplicate SVG IDs detected: {all_ids}"


def test_media_placeholders_structure() -> None:
    html_text = INDEX_HTML.read_text(encoding="utf-8")
    parser = DeckParser()
    parser.feed(html_text)

    assert len(parser.placeholders) == 10, (
        f"Expected 10 .media-placeholder slots across 9 slides, got {len(parser.placeholders)}"
    )
    for idx, ph in enumerate(parser.placeholders, start=1):
        text = ph["text"]
        assert len(text) >= 80, f"Placeholder #{idx} description too short (truncated?): {text!r}"
        assert "assets/" in text, f"Placeholder #{idx} missing .media-meta asset path: {text!r}"
        assert re.search(r"[А-Яа-яЁё]{3,}", text), f"Placeholder #{idx} missing Russian text: {text!r}"
        assert not re.search(r"\bTODO\b", text, flags=re.IGNORECASE), (
            f"Placeholder #{idx} contains a TODO stub: {text!r}"
        )


@pytest.mark.skipif(CHROME_BIN is None, reason="google-chrome not found")
def test_headless_chrome_http_all_slides_and_overflow() -> None:
    handler = functools.partial(QuietHandler, directory=str(PRESENTATION_DIR))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()

    tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    proc = None
    cdp = None
    try:
        proc, cdp = _launch_chrome_cdp(Path(tmpdir.name))
        cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{port}/index.html"})

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if cdp.eval_js("typeof Reveal !== 'undefined' && Reveal.isReady() === true"):
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("Reveal.js did not become ready over http://")

        total = cdp.eval_js("Reveal.getTotalSlides()")
        assert total == 13, f"Reveal.getTotalSlides() == {total}, expected 13"

        cdp.eval_js("Reveal.configure({ transition: 'none' })")

        for idx in range(13):
            cdp.eval_js(f"window.location.hash = '#/{idx}'")
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if cdp.eval_js(f"Reveal.getIndices().h === {idx}"):
                    break
                time.sleep(0.03)
            else:
                raise TimeoutError(f"Failed to navigate to slide #{idx}")
            time.sleep(0.06)

            metrics = cdp.eval_js(
                """
                (() => {
                  const slides = document.querySelector('.reveal .slides');
                  const sec = Reveal.getCurrentSlide();
                  const frame = sec ? sec.querySelector('.slide-frame') : null;
                  const rect = sec ? sec.getBoundingClientRect() : null;
                  const svgs = sec ? Array.from(sec.querySelectorAll('svg')).map(s => {
                    const b = s.getBoundingClientRect();
                    return { w: b.width, h: b.height };
                  }) : [];
                  const colStacks = sec ? Array.from(sec.querySelectorAll('.col-stack')).map(c => ({
                    scrollH: c.scrollHeight,
                    clientH: c.clientHeight,
                  })) : [];
                  return {
                    slidesW: slides.clientWidth,
                    slidesH: slides.clientHeight,
                    secScrollH: sec ? sec.scrollHeight : -1,
                    secScrollW: sec ? sec.scrollWidth : -1,
                    frameClientH: frame ? frame.clientHeight : -1,
                    frameScrollH: frame ? frame.scrollHeight : -1,
                    frameClientW: frame ? frame.clientWidth : -1,
                    frameScrollW: frame ? frame.scrollWidth : -1,
                    rectTop: rect ? rect.top : -1,
                    rectBottom: rect ? rect.bottom : -1,
                    rectLeft: rect ? rect.left : -1,
                    rectRight: rect ? rect.right : -1,
                    svgs,
                    colStacks
                  };
                })()
                """
            )
            slide_num = idx + 1
            assert metrics["secScrollH"] <= metrics["slidesH"] + 2, (
                f"Slide {slide_num} section vertical overflow: {metrics}"
            )
            assert metrics["secScrollW"] <= metrics["slidesW"] + 2, (
                f"Slide {slide_num} section horizontal overflow: {metrics}"
            )
            assert metrics["frameClientH"] > 0, f"Slide {slide_num} missing .slide-frame"
            assert metrics["frameScrollH"] <= metrics["frameClientH"] + 2, (
                f"Slide {slide_num} .slide-frame internal vertical overflow: {metrics}"
            )
            assert metrics["frameScrollW"] <= metrics["frameClientW"] + 2, (
                f"Slide {slide_num} .slide-frame internal horizontal overflow: {metrics}"
            )
            for c_idx, col in enumerate(metrics["colStacks"], start=1):
                assert col["scrollH"] <= col["clientH"] + 2, (
                    f"Slide {slide_num} .col-stack #{c_idx} internal vertical overflow: {col}"
                )
            assert metrics["rectTop"] >= -2 and metrics["rectBottom"] <= 722, (
                f"Slide {slide_num} vertical bounding box outside 1280x720: {metrics}"
            )
            assert metrics["rectLeft"] >= -2 and metrics["rectRight"] <= 1282, (
                f"Slide {slide_num} horizontal bounding box outside 1280x720: {metrics}"
            )
            for s_idx, svg_box in enumerate(metrics["svgs"], start=1):
                assert svg_box["w"] > 0 and svg_box["h"] > 0, (
                    f"Slide {slide_num} SVG #{s_idx} rendered with zero bbox: {svg_box}"
                )

        _assert_no_chrome_errors(cdp, "HTTP 13-slide traversal")
    finally:
        if proc is not None:
            _kill_chrome(proc, cdp)
        tmpdir.cleanup()
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(CHROME_BIN is None, reason="google-chrome not found")
def test_headless_chrome_file_protocol_loads_cleanly() -> None:
    tmpdir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    proc = None
    cdp = None
    try:
        proc, cdp = _launch_chrome_cdp(Path(tmpdir.name))
        cdp.call("Page.navigate", {"url": INDEX_HTML.resolve().as_uri()})

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if cdp.eval_js("typeof Reveal !== 'undefined' && Reveal.isReady() === true"):
                break
            time.sleep(0.05)
        else:
            raise TimeoutError("Reveal.js did not become ready over file://")

        total = cdp.eval_js("Reveal.getTotalSlides()")
        assert total == 13, f"file:// Reveal.getTotalSlides() == {total}, expected 13"
        _assert_no_chrome_errors(cdp, "file:// load")
    finally:
        if proc is not None:
            _kill_chrome(proc, cdp)
        tmpdir.cleanup()
