"""Redact common credential formats from text sent to models or reports."""

import re


PATTERNS = (
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----", re.DOTALL), "[REDACTED PRIVATE KEY]"),
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"), "[REDACTED TOKEN]"),
    (re.compile(r"(?i)([?&](?:api[_-]?key|access[_-]?token|secret|password)=)[^&#\s]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|client[_-]?secret|password|passwd|authorization)\b(\s*[:=]\s*)(['\"])[^'\"]{6,}\3"), r"\1\2'[REDACTED]'")
)


def redact_secrets(text: str) -> str:
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text
