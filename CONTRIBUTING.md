# Contributing to Krang

Thanks for wanting to improve Krang!

## Core Principles

1. **Zero external dependencies:** The backend uses only the Python 3.10+ standard library (`server.py`), and the frontend uses vanilla HTML, CSS, and JavaScript (`static/`). Please do not introduce `pip`, `npm`, or build-step dependencies.
2. **Humans in control:** Keep workspace path validation, CSRF/token checks, and AI Code Guard read-only isolation intact.
3. **Keep changes focused:** Small, well-tested pull requests are much easier to review and merge.

## Local Checks

Before opening a pull request, run all checks from the repository root:

```bash
python3 -m py_compile server.py
python3 -m unittest discover -s tests -v
node --check static/app.js
bash -n install.sh
```

Never commit `config.json`, `data/`, or `uploads/`.
