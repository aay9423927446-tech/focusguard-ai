"""Path-confined text file access for the configured project root."""

import hashlib
import os
import tempfile
from pathlib import Path

from ..secrets import redact_secrets


class ProjectScopeError(PermissionError):
    pass


class ProjectFiles:
    SECRET_MARKERS = (".env", ".pem", ".key", "secret", "credential", "id_rsa", "id_ed25519", "auth.json")

    def __init__(self, root: str | Path, max_bytes=512_000, protected_paths=("agents.json",)):
        self.root = Path(root).resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError("Project root must be a directory")
        restricted_roots = {Path("/"), Path.home().resolve(), Path.home().resolve().parent,
                            Path("/System"), Path("/Library"), Path("/private"), Path("/etc"),
                            Path("/usr"), Path("/var")}
        if self.root in restricted_roots:
            raise ProjectScopeError("Choose a project directory, not a user or system root")
        self.max_bytes = int(max_bytes)
        self.protected_paths = {Path(item).as_posix() for item in protected_paths}

    def resolve(self, relative_path: str) -> Path:
        candidate = Path(relative_path)
        if candidate.is_absolute() or not relative_path or ".." in candidate.parts:
            raise ProjectScopeError("Only relative project paths without parent traversal are allowed")
        if any(marker in candidate.name.casefold() for marker in self.SECRET_MARKERS):
            raise ProjectScopeError("Access to credential-like paths is denied")
        resolved = (self.root / candidate).resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise ProjectScopeError("Path resolves outside the authorized project root")
        return resolved

    def read(self, path: str) -> dict:
        target = self.resolve(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        data = target.read_bytes()
        if len(data) > self.max_bytes:
            raise ValueError(f"File exceeds configured read limit ({self.max_bytes} bytes)")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("Only UTF-8 text files can be read by this adapter") from exc
        return {"path": path, "content": redact_secrets(text), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}

    def write(self, path: str, content: str, expected_sha256: str | None = None) -> dict:
        if Path(path).as_posix() in self.protected_paths:
            raise ProjectScopeError("Agent writes to orchestration policy files are denied")
        target = self.resolve(path)
        encoded = content.encode("utf-8")
        if len(encoded) > self.max_bytes:
            raise ValueError(f"File exceeds configured write limit ({self.max_bytes} bytes)")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Re-resolve after creating directories and immediately before replacement.
        target = self.resolve(path)
        if target.exists():
            if not target.is_file():
                raise ValueError("Only regular text files can be updated")
            current = target.read_bytes()
            current_hash = hashlib.sha256(current).hexdigest()
            if expected_sha256 != current_hash:
                raise ValueError("File changed or expected_sha256 is missing; reread before updating")
        elif expected_sha256 is not None:
            raise ValueError("Expected existing file hash, but target does not exist")
        file_descriptor, temporary = tempfile.mkstemp(prefix=".agent-write-", dir=target.parent)
        try:
            with os.fdopen(file_descriptor, "wb") as stream:
                stream.write(encoded)
                stream.flush()
                os.fsync(stream.fileno())
            if self.resolve(path) != target:
                raise ProjectScopeError("Project path changed during write")
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return {"path": path, "bytes": len(encoded), "sha256": hashlib.sha256(encoded).hexdigest(), "written": True}
