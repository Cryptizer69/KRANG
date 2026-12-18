# Documentation screenshots

The README images use the actual frontend and fictional data from `docs/demo/fixture.js`. Conversations, activity records, review results, file contents and usage indicators are illustrative. No live workspace, configuration, tokens, databases or agent processes are accessed.

`scripts/capture-screenshots.py` builds a self-contained HTML page from the repository's HTML, CSS, fonts, icons and rendering functions. It omits the application initializer and supplies the fixture instead. A content-security policy blocks network connections. Each capture uses a temporary browser profile; motion is paused for a stable image.

Requirements: Python 3.10+ and Chrome or Chromium. No npm or pip dependencies are needed. The script looks for an installed browser or a cached Playwright Chromium; `--browser` accepts another executable path. The offline capture launches Chromium with `--no-sandbox`, so run it only against this trusted local fixture.

**Run in: a terminal inside the Krang checkout on the capture machine**
```bash
python3 scripts/capture-screenshots.py
```

Outputs:

- `docs/images/krang-desktop.png`: 1600 × 1000 pixels.
- `docs/images/krang-mobile.png`: a 430 × 932 viewport rendered at double resolution.

The renderer checks for JavaScript errors, a completed render marker and the expected PNG dimensions. Review the resulting images visually before committing them. Some restricted agent sandboxes block Chromium's process/socket setup; in that case run the same command in the host's normal terminal.

To prepare an offline page for inspection without launching a browser:

**Run in: a terminal inside the Krang checkout on the capture machine**
```bash
python3 scripts/capture-screenshots.py --prepare-only /tmp/krang-demo.html
```

`docs/github.json` contains the suggested repository description and topics. It does not change repository visibility.
