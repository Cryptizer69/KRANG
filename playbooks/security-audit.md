---
name: Security Audit
icon: 🛡
description: Read-only audit of code/config for verified security risks
placeholder: Security Audit: name a file (@file), folder, or system to audit…
permission_mode: readonly
verbosity: detailed
---
Perform a strict, evidence-based security audit of the target code, configuration, or system.

Rules:
- Read and verify the actual files, configs, and call paths before judging. Do NOT modify files or run destructive commands.
- Check authentication, authorization, CSRF, host/origin validation, command/SQL injection, path traversal, stored/reflected XSS, secret handling, file permissions, and network exposure.
- Report ONLY issues directly verified in the inspected material, sorted from Critical to Low.
- For each finding, include: severity, exact file/symbol/line, concrete exploit/failure path, and minimal safe fix.
- Keep optional hardening suggestions clearly separated at the end under "Optional hardening" so verified risks stand out.
