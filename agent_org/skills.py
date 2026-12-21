"""Discover installed skills and load relevant instructions on demand for every role."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .secrets import redact_secrets


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    description: str
    path: Path


class SkillCatalog:
    _catalog_cache = {}

    def __init__(self, roots, max_files=2000, max_skill_chars=6000):
        self.roots = [Path(root).resolve() for root in roots if Path(root).is_dir()]
        self.max_skill_chars = int(max_skill_chars)
        self.max_files = int(max_files)
        cache_key = tuple(str(root) for root in self.roots)
        cached = self._catalog_cache.get(cache_key)
        if cached is not None:
            self.skills = cached
            return
        self.skills = {}
        candidates = []
        for root in self.roots:
            for current, directories, filenames in os.walk(root):
                directories[:] = [name for name in directories if name not in {".git", "node_modules", "__pycache__", ".venv"}]
                if "SKILL.md" in filenames:
                    candidates.append(Path(current) / "SKILL.md")
                    if len(candidates) >= max_files:
                        break
            if len(candidates) >= max_files:
                break
        for path in candidates:
            try:
                prefix = path.read_text(encoding="utf-8")[:8000]
            except (OSError, UnicodeError):
                continue
            name = self._field(prefix, "name") or path.parent.name
            description = self._field(prefix, "description") or ""
            base_id = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or path.parent.name
            skill_id = base_id
            if skill_id in self.skills:
                suffix = path.parent.name.casefold()
                skill_id = f"{base_id}@{suffix}"
            self.skills[skill_id] = Skill(skill_id, name, description, path)
        self._catalog_cache[cache_key] = self.skills

    def refresh(self):
        self._catalog_cache.pop(tuple(str(root) for root in self.roots), None)
        self.__init__(self.roots, max_files=self.max_files, max_skill_chars=self.max_skill_chars)
        return len(self.skills)

    @staticmethod
    def _field(text, key):
        frontmatter = re.match(r"\A---\s*\n(.*?)\n---", text, re.DOTALL)
        if not frontmatter:
            return ""
        match = re.search(rf"^{re.escape(key)}:\s*(.+?)\s*$", frontmatter.group(1), re.MULTILINE)
        if not match:
            return ""
        value = match.group(1).strip().strip("\"'")
        return value

    def search(self, query: str, limit=20) -> list[dict]:
        terms = {word.casefold() for word in re.findall(r"[\w-]{3,}", query)}
        ranked = []
        for skill in self.skills.values():
            text = f"{skill.id} {skill.name} {skill.description}".casefold()
            score = sum(2 if term in skill.name.casefold() else 1 for term in terms if term in text)
            ranked.append((score, skill))
        ranked.sort(key=lambda item: (-item[0], item[1].name.casefold()))
        matches = [skill for score, skill in ranked if score > 0]
        if not matches:
            matches = [skill for _, skill in ranked]
        return [{"id": skill.id, "name": skill.name, "description": skill.description[:500]} for skill in matches[:max(0, limit)]]

    def load(self, skill_id: str, offset=0) -> dict:
        if skill_id not in self.skills:
            raise KeyError(f"Unknown installed skill: {skill_id}")
        if not isinstance(offset, int) or offset < 0:
            raise ValueError("Skill offset must be a non-negative integer")
        skill = self.skills[skill_id]
        text = redact_secrets(skill.path.read_text(encoding="utf-8"))
        if offset > len(text):
            raise ValueError("Skill offset is past the end of the instructions")
        chunk = text[offset:offset + self.max_skill_chars]
        next_offset = offset + len(chunk)
        return {"id": skill.id, "name": skill.name, "source": str(skill.path), "offset": offset,
                "total_chars": len(text), "next_offset": next_offset if next_offset < len(text) else None,
                "instructions": chunk}

    def relevant_instructions(self, query: str, limit=2) -> str:
        selected = self.search(query, limit)
        blocks = []
        for item in selected:
            skill = self.load(item["id"])
            blocks.append(f"### {skill['name']} ({skill['id']})\n{skill['instructions']}")
        return "\n\n".join(blocks)
