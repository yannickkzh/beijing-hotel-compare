"""
Milestone M4 Dual-Mode Real Headless Chrome CDP E2E & Booking Link Verification.

Runs standalone via:
    python tests/e2e_browser_verify.py

Zero external WebSocket packages required (uses a minimal stdlib RFC6455 client).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
CHROME_PATH = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
BEIJING_TZ = timezone(timedelta(hours=8))


def beijing_today_str(offset_days: int = 0) -> str:
    return (datetime.now(BEIJING_TZ).date() + timedelta(days=offset_days)).isoformat()


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_http_ready(url: str, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    last_err: Optional[Exception] = None
    while time.monotonic() < deadline:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code < 500:
                return
        except Exception as exc:
            last_err = exc
        time.sleep(0.2)
    raise RuntimeError(f"Server not ready at {url} within {timeout}s: {last_err}")


class SimpleWebSocket:
    """Minimal pure-Python RFC6455 client for local Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 20.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Unsupported WS scheme: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._buf = bytearray()

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("WebSocket handshake closed prematurely")
            self._buf.extend(chunk)

        sep = self._buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._buf[:sep])
        del self._buf[: sep + 4]

        status_line = header_bytes.split(b"\r\n", 1)[0].decode("latin1")
        if "101" not in status_line:
            raise ConnectionError(f"WebSocket handshake failed: {status_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept.encode("ascii") not in header_bytes:
            raise ConnectionError("Invalid Sec-WebSocket-Accept from Chrome CDP")

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("WebSocket closed while reading")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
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
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout: Optional[float] = None) -> str:
        if timeout is not None:
            self._sock.settimeout(timeout)
        fragments: List[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x8:
                raise ConnectionError("WebSocket closed by remote")
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue

            fragments.append(payload)
            if fin:
                return b"".join(fragments).decode("utf-8", errors="replace")

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class CDPPage:
    """High-level wrapper over a single Chrome CDP target."""

    def __init__(self, ws_url: str, target_id: str, cdp_http_base: str) -> None:
        self.ws = SimpleWebSocket(ws_url, timeout=25.0)
        self.target_id = target_id
        self.cdp_http_base = cdp_http_base
        self._msg_id = 0
        self.console_errors: List[str] = []
        self.page_errors: List[str] = []

        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Log.enable")
        self.call("Network.enable")

    def _record_event(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method")
        params = msg.get("params", {})
        if method == "Runtime.consoleAPICalled":
            if params.get("type") == "error":
                args = params.get("args", [])
                parts = [str(a.get("value") or a.get("description") or "") for a in args]
                self.console_errors.append(" ".join(parts).strip() or "console.error")
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            ex = details.get("exception", {})
            text = ex.get("description") or details.get("text") or "Uncaught page exception"
            self.page_errors.append(str(text))
        elif method == "Log.entryAdded":
            entry = params.get("entry", {})
            if entry.get("level") == "error":
                url = entry.get("url", "")
                if "favicon" not in url.lower():
                    self.console_errors.append(f"[{entry.get('source')}] {entry.get('text')}")

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Dict[str, Any]:
        self._msg_id += 1
        req_id = self._msg_id
        self.ws.send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP call timed out: {method}")
            raw = self.ws.recv_text(timeout=remaining)
            msg = json.loads(raw)
            if "method" in msg:
                self._record_event(msg)
                continue
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error on {method}: {msg['error']}")
                return msg.get("result", {})

    def drain_events(self, wait_seconds: float = 0.25) -> None:
        end = time.monotonic() + wait_seconds
        while time.monotonic() < end:
            try:
                raw = self.ws.recv_text(timeout=0.05)
                msg = json.loads(raw)
                if "method" in msg:
                    self._record_event(msg)
            except (socket.timeout, TimeoutError):
                break

    def clear_errors(self) -> None:
        self.drain_events(0.1)
        self.console_errors.clear()
        self.page_errors.clear()

    def set_viewport(self, width: int, height: int) -> None:
        self.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": width < 600,
            },
        )

    def navigate(self, url: str, settle_seconds: float = 0.8) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for(
            "document.readyState === 'complete'",
            timeout=25.0,
            desc=f"page readyState complete for {url}",
        )
        time.sleep(settle_seconds)
        self.drain_events(0.25)

    def eval_js(self, expr: str) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception evaluating `{expr[:80]}`: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def wait_for(self, js_expr: str, timeout: float = 15.0, desc: str = "condition") -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            val = self.eval_js(js_expr)
            if val:
                return val
            time.sleep(0.12)
        raise TimeoutError(f"Timed out waiting for {desc} ({timeout}s)")

    def click_selector(self, selector: str) -> None:
        rect = self.eval_js(
            f"""(() => {{
                const el = document.querySelector({json.dumps(selector)});
                if (!el) return null;
                el.scrollIntoView({{block: 'center', inline: 'center'}});
                const r = el.getBoundingClientRect();
                return {{ x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height }};
            }})()"""
        )
        if not rect or rect["w"] <= 0 or rect["h"] <= 0:
            raise AssertionError(f"Element not clickable or zero-sized: {selector} -> {rect}")
        x, y = rect["x"], rect["y"]
        for event_type in ("mouseMoved", "mousePressed", "mouseReleased"):
            params: Dict[str, Any] = {"type": event_type, "x": x, "y": y}
            if event_type in ("mousePressed", "mouseReleased"):
                params["button"] = "left"
                params["clickCount"] = 1
            self.call("Input.dispatchMouseEvent", params)
        self.drain_events(0.15)

    def close(self) -> None:
        self.ws.close()
        try:
            httpx.get(f"{self.cdp_http_base}/json/close/{self.target_id}", timeout=3.0)
        except Exception:
            pass


class ChromeSession:
    """Context manager managing a headless Chrome process + temporary user data dir."""

    def __init__(self) -> None:
        if not CHROME_PATH.exists():
            raise FileNotFoundError(f"Chrome executable not found at {CHROME_PATH}")
        self.port = find_free_port()
        self.cdp_base = f"http://127.0.0.1:{self.port}"
        self.user_data_dir = Path(tempfile.mkdtemp(prefix="chrome_e2e_"))
        self.proc: Optional[subprocess.Popen[bytes]] = None

    def __enter__(self) -> "ChromeSession":
        cmd = [
            str(CHROME_PATH),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--disable-background-networking",
            f"--remote-debugging-port={self.port}",
            f"--user-data-dir={self.user_data_dir}",
            "about:blank",
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        wait_for_http_ready(f"{self.cdp_base}/json/version", timeout=20.0)
        return self

    def new_page(self) -> CDPPage:
        resp = httpx.put(f"{self.cdp_base}/json/new?about:blank", timeout=5.0)
        if resp.status_code >= 400:
            resp = httpx.get(f"{self.cdp_base}/json/new?about:blank", timeout=5.0)
        resp.raise_for_status()
        target = resp.json()
        return CDPPage(target["webSocketDebuggerUrl"], target["id"], self.cdp_base)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        shutil.rmtree(self.user_data_dir, ignore_errors=True)


@dataclass
class VerificationReport:
    mode_a_desktop: Dict[str, Any] = field(default_factory=dict)
    mode_a_mobile: Dict[str, Any] = field(default_factory=dict)
    booking_link_checks: List[Dict[str, Any]] = field(default_factory=list)
    mode_b_mock_live: Dict[str, Any] = field(default_factory=dict)


def _assert_no_overflow_and_no_errors(page: CDPPage, label: str) -> Dict[str, Any]:
    page.drain_events(0.3)
    overflow = page.eval_js(
        "({ scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth })"
    )
    assert overflow["scrollWidth"] <= overflow["innerWidth"], (
        f"[{label}] Horizontal overflow detected: {overflow}"
    )
    assert len(page.console_errors) == 0, f"[{label}] console.error: {page.console_errors}"
    assert len(page.page_errors) == 0, f"[{label}] pageerror: {page.page_errors}"
    return overflow


def _run_mode_a_viewport(
    chrome: ChromeSession, base_url: str, width: int, height: int, label: str
) -> Tuple[Dict[str, Any], List[Dict[str, str]]]:
    page = chrome.new_page()
    try:
        page.set_viewport(width, height)
        page.navigate(base_url, settle_seconds=0.8)

        # Wait for initial hotel list & comparison panel to finish loading
        page.wait_for(
            "document.querySelectorAll('#hotelList .hotel-item').length > 0",
            timeout=20.0,
            desc=f"{label}: initial hotel list",
        )
        page.wait_for(
            "document.querySelectorAll('#comparePanel .platform-card').length === 3",
            timeout=25.0,
            desc=f"{label}: initial 3 platform cards",
        )

        # 1. Verify magnifying glass <svg> bounding box sits inside #searchInput bounding box
        icon_geom = page.eval_js(
            """(() => {
                const input = document.getElementById('searchInput');
                const svg = document.querySelector('.search-input-wrap svg.search-icon');
                if (!input || !svg) return null;
                const ir = input.getBoundingClientRect();
                const sr = svg.getBoundingClientRect();
                return { input: ir.toJSON(), svg: sr.toJSON() };
            })()"""
        )
        assert icon_geom is not None, f"[{label}] Missing #searchInput or svg.search-icon"
        ir, sr = icon_geom["input"], icon_geom["svg"]
        assert sr["width"] > 0 and sr["height"] > 0, f"[{label}] SVG has zero size: {sr}"
        assert sr["left"] >= ir["left"] and sr["right"] <= ir["right"], (
            f"[{label}] SVG not horizontally inside #searchInput: svg={sr}, input={ir}"
        )
        assert sr["top"] >= ir["top"] and sr["bottom"] <= ir["bottom"], (
            f"[{label}] SVG not vertically inside #searchInput: svg={sr}, input={ir}"
        )

        # 2. Verify dynamic UTC+8 default dates
        dates_dom = page.eval_js(
            "({ checkin: document.getElementById('checkinInput').value, checkout: document.getElementById('checkoutInput').value })"
        )
        expected_ci = beijing_today_str(0)
        expected_co = beijing_today_str(1)
        assert dates_dom["checkin"] == expected_ci, f"[{label}] Expected checkin {expected_ci}, got {dates_dom}"
        assert dates_dom["checkout"] == expected_co, f"[{label}] Expected checkout {expected_co}, got {dates_dom}"

        # 3. Conflicting filter + autocomplete search + filter reconciliation
        page.eval_js(
            """(() => {
                const sel = document.getElementById('districtSelect');
                sel.value = '海淀区';
                sel.dispatchEvent(new Event('change', { bubbles: true }));
            })()"""
        )
        page.wait_for(
            "document.getElementById('hotelCountSummary').textContent.includes('共找到')",
            timeout=10.0,
            desc=f"{label}: conflicting filter loaded",
        )

        # Type "国贸" into #searchInput
        page.click_selector("#searchInput")
        page.eval_js(
            """(() => {
                const el = document.getElementById('searchInput');
                el.focus();
                el.value = '';
            })()"""
        )
        page.call("Input.insertText", {"text": "国贸"})

        page.wait_for(
            "!document.getElementById('suggestDropdown').hidden && Array.from(document.querySelectorAll('#suggestDropdown .suggest-item .suggest-name')).some(el => el.textContent.includes('国贸'))",
            timeout=10.0,
            desc=f"{label}: suggest dropdown items for 国贸 visible",
        )
        suggest_texts = page.eval_js(
            "Array.from(document.querySelectorAll('#suggestDropdown .suggest-item .suggest-name')).map(el => el.textContent.trim())"
        )
        assert any("国贸" in t for t in suggest_texts), f"[{label}] Unexpected suggestions: {suggest_texts}"

        # Click top suggestion ("北京国贸大酒店") -> triggers filter reconciliation
        page.click_selector("#suggestDropdown .suggest-item[data-suggest-idx='0']")
        page.wait_for(
            "document.querySelector('#comparePanel .compare-title')?.textContent?.includes('国贸')",
            timeout=25.0,
            desc=f"{label}: comparePanel loaded selected 国贸 hotel",
        )
        reconciled_district = page.eval_js("document.getElementById('districtSelect').value")
        assert reconciled_district == "", f"[{label}] Filter reconciliation failed, district={reconciled_district!r}"

        # 4. Verify 3 platform status cards & valid non-placeholder booking links
        page.wait_for(
            "document.querySelectorAll('#comparePanel .platform-card').length === 3",
            timeout=25.0,
            desc=f"{label}: 3 platform cards rendered",
        )
        cards = page.eval_js(
            """Array.from(document.querySelectorAll('#comparePanel .platform-card')).map(card => ({
                brand: card.querySelector('.platform-brand')?.textContent?.trim() || '',
                status: card.querySelector('.status-pill')?.textContent?.trim() || '',
                href: card.querySelector('a.platform-go-btn')?.getAttribute('href') || '',
                text: card.querySelector('a.platform-go-btn')?.textContent?.trim() || ''
            }))"""
        )
        assert len(cards) == 3
        brands_seen = {c["brand"] for c in cards}
        assert brands_seen == {"携程", "美团", "飞猪"}, f"[{label}] Unexpected brands: {brands_seen}"
        valid_status_labels = {"实时有房", "反爬风控受限", "需登录查看", "请求超时", "暂无可售房型", "获取异常"}
        for c in cards:
            assert c["status"] in valid_status_labels, f"[{label}] Unexpected status pill: {c}"
            parsed = urlparse(c["href"])
            assert parsed.scheme in {"http", "https"} and parsed.netloc, f"[{label}] Invalid URL: {c}"
            for bad in ("ct_", "mt_", "fg_"):
                assert bad not in c["href"], f"[{label}] Synthetic ID leaked into URL: {c['href']}"

        overflow_compare = _assert_no_overflow_and_no_errors(page, f"{label}-compare")

        # 5. Invalid date test (checkout <= checkin) -> inline Chinese error banner
        page.eval_js(
            """(() => {
                const ci = document.getElementById('checkinInput').value;
                const co = document.getElementById('checkoutInput');
                co.value = ci;
                co.dispatchEvent(new Event('change', { bubbles: true }));
            })()"""
        )
        page.wait_for(
            "!document.getElementById('dateErrorBanner').hidden && document.getElementById('dateErrorBanner').textContent.includes('晚于入住日期')",
            timeout=5.0,
            desc=f"{label}: invalid date error banner",
        )
        assert page.eval_js(
            "document.getElementById('comparePanel').textContent.includes('入离日期无效')"
        ), f"[{label}] Compare panel missing invalid date empty state"

        # Restore valid dates
        page.click_selector("[data-action='restore-dates']")
        page.wait_for(
            "document.getElementById('dateErrorBanner').hidden && document.querySelectorAll('#comparePanel .platform-card').length === 3",
            timeout=25.0,
            desc=f"{label}: restored valid dates",
        )

        # 6. Unmatched search -> #hotelList empty state + stale #comparePanel cleared
        page.eval_js(
            """(() => {
                const el = document.getElementById('searchInput');
                el.value = '不存在的酒店XYZ999';
                el.dispatchEvent(new Event('input', { bubbles: true }));
            })()"""
        )
        page.wait_for(
            "document.getElementById('hotelCountSummary').textContent.includes('0 家') && document.getElementById('hotelList').textContent.includes('没有找到')",
            timeout=10.0,
            desc=f"{label}: empty hotel list state",
        )
        compare_empty_text = page.eval_js("document.getElementById('comparePanel').textContent")
        assert "未找到符合条件的北京酒店" in compare_empty_text, (
            f"[{label}] Stale comparePanel not cleared on empty search: {compare_empty_text}"
        )
        assert page.eval_js("document.querySelectorAll('#comparePanel .platform-card').length === 0")

        overflow_empty = _assert_no_overflow_and_no_errors(page, f"{label}-empty")

        return (
            {
                "viewport": f"{width}x{height}",
                "svg_inside_input": True,
                "default_dates": dates_dom,
                "suggestions_count": len(suggest_texts),
                "filter_reconciled": True,
                "platform_cards": cards,
                "invalid_date_handled": True,
                "empty_search_cleared_stale_panel": True,
                "overflow_compare": overflow_compare,
                "overflow_empty": overflow_empty,
                "console_errors": 0,
                "page_errors": 0,
            },
            cards,
        )
    finally:
        page.close()


def _verify_booking_urls_in_real_chrome(
    chrome: ChromeSession, cards: List[Dict[str, str]]
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    login_wall_markers = ("login.taobao.com", "passport.ctrip.com", "登录首页", "美团网账号登录")

    for card in cards:
        brand = card["brand"]
        url = card["href"]
        page = chrome.new_page()
        try:
            page.set_viewport(1280, 800)
            page.navigate(url, settle_seconds=3.0)
            info = page.eval_js(
                """({
                    finalUrl: window.location.href,
                    title: document.title || '',
                    bodyTextLen: (document.body?.innerText || '').trim().length,
                    bodySnippet: (document.body?.innerText || '').trim().slice(0, 220)
                })"""
            )
            final_url = info["finalUrl"]
            title = info["title"]
            body_snippet = info["bodySnippet"]
            combined = f"{final_url}\n{title}\n{body_snippet}".lower()

            assert info["bodyTextLen"] > 20, f"[{brand}] Blank body at {final_url}"
            assert "404" not in title and "not found" not in title.lower(), (
                f"[{brand}] 404 page at {final_url}: title={title!r}"
            )
            for marker in login_wall_markers:
                assert marker.lower() not in combined, (
                    f"[{brand}] Forced login wall ({marker}) at {final_url}: title={title!r}"
                )

            if brand == "携程":
                assert "m.ctrip.com" in final_url or "携程" in title or "携程" in body_snippet
            elif brand == "美团":
                assert "meituan.com" in final_url or "美团" in title or "美团" in body_snippet
            elif brand == "飞猪":
                assert "fliggy.com" in final_url or "飞猪" in title or "飞猪" in body_snippet

            results.append(
                {
                    "platform": brand,
                    "requested_url": url,
                    "final_url": final_url,
                    "title": title,
                    "body_text_len": info["bodyTextLen"],
                    "passed": True,
                }
            )
        finally:
            page.close()
    return results


def _launch_mode_b_mock_server(port: int) -> subprocess.Popen[bytes]:
    """Launch an isolated Uvicorn server process with MockTransport OTA adapters (no edits to app/main.py)."""
    runner_code = f"""
import json
import httpx
import uvicorn
from app import service
from app.adapters.live_ota import CtripAdapter, MeituanAdapter, FliggyAdapter
from app.main import app

ctrip_html = '<html><body><script>window.__NFES_DATA__=' + json.dumps({{
    "hotelList": [{{
        "hotelName": "北京国贸大酒店",
        "latitude": 39.9096,
        "longitude": 116.4586,
        "rooms": [
            {{"roomName": "豪华大床房(无早/免费取消)", "price": 1880}},
            {{"roomName": "行政双床房(含双早/免费取消)", "price": 2380}},
            {{"roomName": "特惠大床房(无早/不可取消)", "price": 1620}}
        ]
    }}]
}}, ensure_ascii=False) + ';</script></body></html>'

meituan_json = {{
    "data": {{
        "searchresult": [{{
            "name": "北京国贸大酒店",
            "lat": 39.9096,
            "lng": 116.4586,
            "rooms": [
                {{
                    "roomName": "高级大床房(无早·可免费取消)",
                    "salePrice": 1760,
                    "originalPrice": 1960,
                    "isMemberOnly": True,
                    "memberTag": "美团黑钻专享"
                }},
                {{"roomName": "标准双床房(2份早餐·免费取消)", "salePrice": 2250}}
            ]
        }}]
    }}
}}

fliggy_html = '<html><body><script>window.__INITIAL_STATE__=' + json.dumps({{
    "hotelList": [{{
        "hotelName": "北京国贸大酒店",
        "latitude": 39.9096,
        "longitude": 116.4586,
        "roomList": [
            {{"roomName": "精选大床房(无早/免费取消)", "price": 1850}},
            {{"roomName": "尊享双床房(含2早/免费取消)", "price": 2340}}
        ]
    }}]
}}, ensure_ascii=False) + ';</script></body></html>'

service.ADAPTERS = [
    CtripAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(200, headers={{"content-type": "text/html; charset=utf-8"}}, text=ctrip_html))),
    MeituanAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=meituan_json))),
    FliggyAdapter(transport=httpx.MockTransport(lambda req: httpx.Response(200, headers={{"content-type": "text/html; charset=utf-8"}}, text=fliggy_html))),
]
uvicorn.run(app, host="127.0.0.1", port={port}, log_level="warning")
"""
    return subprocess.Popen(
        [sys.executable, "-c", runner_code],
        cwd=str(REPO_ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _run_mode_b(chrome: ChromeSession, base_url: str) -> Dict[str, Any]:
    page = chrome.new_page()
    try:
        page.set_viewport(1280, 800)
        page.navigate(base_url, settle_seconds=0.8)

        page.wait_for(
            "document.querySelectorAll('#hotelList .hotel-item').length > 0",
            timeout=15.0,
            desc="Mode B: initial hotel list loaded",
        )

        # Search and select 北京国贸大酒店 to match MockTransport fixture
        page.click_selector("#searchInput")
        page.eval_js(
            """(() => {
                const el = document.getElementById('searchInput');
                el.focus();
                el.value = '';
            })()"""
        )
        page.call("Input.insertText", {"text": "国贸"})
        page.wait_for(
            "!document.getElementById('suggestDropdown').hidden && Array.from(document.querySelectorAll('#suggestDropdown .suggest-item .suggest-name')).some(el => el.textContent.includes('北京国贸大酒店'))",
            timeout=10.0,
            desc="Mode B: suggest dropdown for 北京国贸大酒店",
        )
        page.click_selector("#suggestDropdown .suggest-item[data-suggest-idx='0']")

        page.wait_for(
            "document.querySelector('#comparePanel .compare-title')?.textContent?.includes('北京国贸大酒店') && document.querySelectorAll('#comparePanel .group-card').length >= 3",
            timeout=20.0,
            desc="Mode B: live room comparison groups rendered",
        )

        # Verify badges: 全网最低, 省 ¥XX, 会员专享
        badges = page.eval_js(
            """({
                groupCount: document.querySelectorAll('#comparePanel .group-card').length,
                lowestBadges: Array.from(document.querySelectorAll('#comparePanel .badge-lowest')).map(el => el.textContent.trim()),
                saveBadges: Array.from(document.querySelectorAll('#comparePanel .badge-save')).map(el => el.textContent.trim()),
                memberBadges: Array.from(document.querySelectorAll('#comparePanel .badge-member')).map(el => el.textContent.trim()),
                liveCards: document.querySelectorAll('#comparePanel .platform-card.is-live').length
            })"""
        )
        assert badges["liveCards"] == 3, f"Expected 3 live platform cards: {badges}"
        assert badges["groupCount"] == 3, f"Expected 3 room comparison groups: {badges}"
        assert any("全网最低" in b for b in badges["lowestBadges"])
        assert any("省 ¥" in b for b in badges["saveBadges"])
        assert any("美团黑钻专享" in b or "会员专享" in b for b in badges["memberBadges"])

        # Toggle room filter pills: 大床 -> 2 groups (free cancel + non-refundable)
        page.click_selector("button.filter-btn[data-bed='大床']")
        page.wait_for(
            "document.querySelector('button.filter-btn[data-bed=\"大床\"]').classList.contains('active') && document.querySelectorAll('#comparePanel .group-card').length === 2",
            timeout=10.0,
            desc="Mode B: 大床 filter -> 2 groups",
        )
        king_count = page.eval_js("document.querySelectorAll('#comparePanel .group-card').length")

        # Toggle 免费取消 on top of 大床 -> 1 group
        page.click_selector("button.filter-btn[data-action='room-cancel']")
        page.wait_for(
            "document.querySelector('button.filter-btn[data-action=\"room-cancel\"]').classList.contains('active') && document.querySelectorAll('#comparePanel .group-card').length === 1",
            timeout=10.0,
            desc="Mode B: 大床 + 免费取消 -> 1 group",
        )
        king_free_count = page.eval_js("document.querySelectorAll('#comparePanel .group-card').length")

        # Reset room filters, then click 双床 + 含早餐 -> 1 group
        page.click_selector("button.filter-btn[data-action='room-reset']")
        page.wait_for(
            "document.querySelectorAll('#comparePanel .group-card').length === 3",
            timeout=10.0,
            desc="Mode B: reset room filters -> 3 groups",
        )
        page.click_selector("button.filter-btn[data-bed='双床']")
        page.wait_for(
            "document.querySelector('button.filter-btn[data-bed=\"双床\"]').classList.contains('active') && document.querySelectorAll('#comparePanel .group-card').length === 1",
            timeout=10.0,
            desc="Mode B: 双床 -> 1 group",
        )
        page.click_selector("button.filter-btn[data-action='room-breakfast']")
        page.wait_for(
            "document.querySelector('button.filter-btn[data-action=\"room-breakfast\"]').classList.contains('active') && document.querySelectorAll('#comparePanel .group-card').length === 1",
            timeout=10.0,
            desc="Mode B: 双床 + 含早餐 -> 1 group",
        )
        twin_breakfast_count = page.eval_js("document.querySelectorAll('#comparePanel .group-card').length")

        overflow = _assert_no_overflow_and_no_errors(page, "ModeB-mock-live")
        return {
            "initial_live_cards": badges["liveCards"],
            "initial_group_count": badges["groupCount"],
            "lowest_badges": badges["lowestBadges"],
            "save_badges": badges["saveBadges"],
            "member_badges": badges["memberBadges"],
            "filtered_counts": {
                "king": king_count,
                "king_free_cancel": king_free_count,
                "twin_breakfast": twin_breakfast_count,
            },
            "overflow": overflow,
            "console_errors": 0,
            "page_errors": 0,
        }
    finally:
        page.close()


def main() -> int:
    report = VerificationReport()
    prod_port = find_free_port()
    mock_port = find_free_port()
    prod_proc: Optional[subprocess.Popen[bytes]] = None
    mock_proc: Optional[subprocess.Popen[bytes]] = None

    try:
        # Mode A: Real production Uvicorn server
        prod_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(prod_port),
                "--log-level",
                "warning",
            ],
            cwd=str(REPO_ROOT),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        prod_url = f"http://127.0.0.1:{prod_port}"
        wait_for_http_ready(f"{prod_url}/api/filters", timeout=20.0)

        with ChromeSession() as chrome:
            report.mode_a_desktop, desktop_cards = _run_mode_a_viewport(
                chrome, prod_url, 1280, 800, "ModeA-Desktop-1280x800"
            )
            report.mode_a_mobile, _ = _run_mode_a_viewport(
                chrome, prod_url, 375, 812, "ModeA-Mobile-375x812"
            )
            report.booking_link_checks = _verify_booking_urls_in_real_chrome(
                chrome, desktop_cards
            )

        # Shutdown Mode A before starting Mode B
        prod_proc.terminate()
        prod_proc.wait(timeout=5)
        prod_proc = None

        # Mode B: Test-only MockTransport Uvicorn server
        mock_proc = _launch_mode_b_mock_server(mock_port)
        mock_url = f"http://127.0.0.1:{mock_port}"
        wait_for_http_ready(f"{mock_url}/api/filters", timeout=20.0)

        with ChromeSession() as chrome:
            report.mode_b_mock_live = _run_mode_b(chrome, mock_url)

        print(
            json.dumps(
                {
                    "status": "PASS",
                    "mode_a_desktop": report.mode_a_desktop,
                    "mode_a_mobile": report.mode_a_mobile,
                    "booking_link_checks": report.booking_link_checks,
                    "mode_b_mock_live": report.mode_b_mock_live,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        for proc in (prod_proc, mock_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


if __name__ == "__main__":
    raise SystemExit(main())
