#!/usr/bin/env python3
"""Capture the real frontend with fictional data, without starting Krang's server."""
import argparse
import base64
import mimetypes
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def data_url(relative):
    path = ROOT / relative
    mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return "data:" + mime + ";base64," + base64.b64encode(path.read_bytes()).decode()


def build_demo():
    html = (ROOT / "static/index.html").read_text()
    css = (ROOT / "static/style.css").read_text()
    css = re.sub(r'/static/([^"\')]+)', lambda match: data_url("static/" + match[1]), css)
    css += "\n* { animation: none !important; transition: none !important; caret-color: transparent !important; }\n"
    html = re.sub(r'<link rel="stylesheet"[^>]+>', lambda _: "<style>" + css + "</style>", html)
    html = re.sub(r'<link rel="manifest"[^>]+>', "", html)

    def script(match):
        relative = match[1].split("?", 1)[0].lstrip("/")
        if relative == "static/app.js":
            return ""  # The fixture initializes rendering; no backend, events or live data.
        text = (ROOT / relative).read_text().replace("</script", "<\\/script")
        return "<script>" + text + "</script>"

    html = re.sub(r'<script src="([^\"]+)"></script>', script, html)
    html = re.sub(r'(["\'])/static/([^"\']+)\1', lambda match: match[1] + data_url("static/" + match[2].split("?", 1)[0]) + match[1], html)
    fixture = (ROOT / "docs/demo/fixture.js").read_text().replace("</script", "<\\/script")
    policy = '<meta http-equiv="Content-Security-Policy" content="default-src data: \'unsafe-inline\'; connect-src \'none\'">'
    html = html.replace("<head>", "<head>\n" + policy)
    return html.replace("</body>", "<script>" + fixture + "</script>\n</body>")


def browser_path(explicit):
    if explicit:
        return explicit
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    cached = sorted((Path.home() / ".cache/ms-playwright").glob("chromium-*/chrome-linux*/chrome"))
    if cached:
        return str(cached[-1])
    mac = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    if mac.is_file():
        return str(mac)
    raise SystemExit("Chrome/Chromium not found; supply --browser /path/to/chrome.")


def run_browser(command):
    result = subprocess.run(command, capture_output=True, text=True, timeout=45)
    if result.returncode:
        raise SystemExit("Chromium failed:\n" + result.stderr[-2500:])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser")
    parser.add_argument("--prepare-only", type=Path, help="Write the offline HTML without launching a browser.")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "docs/images")
    args = parser.parse_args()
    html = build_demo()
    if args.prepare_only:
        args.prepare_only.parent.mkdir(parents=True, exist_ok=True)
        args.prepare_only.write_text(html)
        print(args.prepare_only)
        return
    browser = browser_path(args.browser)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="krang-screenshots-") as temporary:
        directory = Path(temporary)
        page = directory / "demo.html"
        page.write_text(html)
        base = [browser, "--headless=old", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                "--disable-background-networking", "--no-first-run", "--no-default-browser-check",
                "--hide-scrollbars", "--lang=en-US", "--virtual-time-budget=5000",
                "--user-data-dir=" + str(directory / "profile")]
        for name, width, height, scale in (("krang-desktop.png", 1600, 1000, 1), ("krang-mobile.png", 430, 932, 2)):
            flags = ["--window-size=" + str(width) + "," + str(height), "--force-device-scale-factor=" + str(scale)]
            dom = run_browser(base + flags + ["--dump-dom", page.as_uri()]).stdout
            if 'data-demo-ready="true"' not in dom or 'data-demo-error=' in dom:
                error = re.search(r'data-demo-error="([^\"]*)"', dom)
                raise SystemExit("Demo did not render cleanly: " + (error[1] if error else "ready marker missing"))
            output = args.output_dir / name
            run_browser(base + flags + ["--screenshot=" + str(output.resolve()), page.as_uri()])
            raw = output.read_bytes()
            if raw[:8] != b"\x89PNG\r\n\x1a\n":
                raise SystemExit("Invalid screenshot: " + str(output))
            dimensions = struct.unpack(">II", raw[16:24])
            if dimensions != (width * scale, height * scale):
                raise SystemExit("Unexpected screenshot dimensions: " + str(dimensions))
            print(str(output) + " (" + str(dimensions[0]) + " x " + str(dimensions[1]) + ")")


if __name__ == "__main__":
    main()
