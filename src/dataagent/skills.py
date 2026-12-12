"""Progressive Skill Registry supporting standard SKILL.md packages and flat .md manuals."""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_FRONTMATTER_RE = re.compile(r"^\s*---\s*\n(.*?)\n---\s*(?:\n|$)", re.DOTALL)
_SLASH_CMD_RE = re.compile(r"^\s*[/\\]([A-Za-z0-9][A-Za-z0-9._-]{0,63})(?:\s+(.*))?$", re.DOTALL)
_INTERNAL_FLAT_SKILLS = {"init_setup.md"}


@dataclass
class SkillSpec:
    name: str
    description: str
    rel_path: str  # relative to skills_dir, e.g. "scorecard-ml/SKILL.md" or "impala_dialect.md"
    is_package: bool = False
    enabled: bool = True
    references: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "rel_path": self.rel_path,
            "path": f"skills/{self.rel_path}",
            "is_package": self.is_package,
            "enabled": self.enabled,
            "references": list(self.references),
        }


def _parse_frontmatter(raw_text: str, fallback_name: str) -> tuple[str, str, str]:
    """Return (name, description, body) from markdown text with optional YAML frontmatter."""
    name = fallback_name
    desc = ""
    body = raw_text

    m = _FRONTMATTER_RE.match(raw_text)
    if m:
        body = raw_text[m.end():].lstrip("\n")
        try:
            meta = yaml.safe_load(m.group(1))
            if isinstance(meta, dict):
                if meta.get("name"):
                    name = str(meta["name"]).strip()
                if meta.get("description"):
                    desc = " ".join(str(meta["description"]).split()).strip()
        except Exception:
            pass

    if not desc:
        for line in body.splitlines():
            s = line.strip().lstrip("#").strip()
            if s:
                desc = s[:140]
                break
    return name, desc or f"{name} 分析技能", body


class SkillRegistry:
    """Discovers, caches, toggles, and installs Skills inside `skills/` without extra tools."""

    def __init__(self, skills_dir: Path | None, project_root: Path):
        self.skills_dir = skills_dir.resolve() if skills_dir is not None else (project_root.resolve() / "skills")
        self.project_root = project_root.resolve()
        self._state_file = self.project_root / ".dataagent" / "skills_state.json"

    def _load_disabled(self) -> set[str]:
        if not self._state_file.is_file():
            return set()
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            items = data.get("disabled") if isinstance(data, dict) else []
            return {str(x).strip().lower() for x in (items or []) if str(x).strip()}
        except Exception:
            return set()

    def _save_disabled(self, disabled: set[str]) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {"disabled": sorted(disabled)}
        self._state_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def list_skills(self, *, include_disabled: bool = True) -> list[SkillSpec]:
        if not self.skills_dir.is_dir():
            return []
        disabled = self._load_disabled()
        specs: list[SkillSpec] = []
        seen_names: set[str] = set()

        # 1. Standard SKILL.md package directories first (higher precedence)
        for child in sorted(self.skills_dir.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_dir() or child.name.startswith((".", "_")):
                continue
            skill_md = child / "SKILL.md"
            if not skill_md.is_file():
                continue
            raw = skill_md.read_text(encoding="utf-8", errors="replace")
            name, desc, _ = _parse_frontmatter(raw, fallback_name=child.name)
            key = name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            refs: list[str] = []
            for sub in ("references", "templates", "scripts"):
                sub_dir = child / sub
                if sub_dir.is_dir():
                    for rf in sorted(sub_dir.rglob("*")):
                        if rf.is_file() and not rf.name.startswith("."):
                            refs.append(rf.relative_to(self.skills_dir).as_posix())
            enabled = key not in disabled
            if include_disabled or enabled:
                specs.append(
                    SkillSpec(
                        name=name,
                        description=desc,
                        rel_path=skill_md.relative_to(self.skills_dir).as_posix(),
                        is_package=True,
                        enabled=enabled,
                        references=refs[:20],
                    )
                )

        # 2. Legacy flat *.md manuals inside skills/
        for child in sorted(self.skills_dir.iterdir(), key=lambda p: p.name.lower()):
            if not child.is_file() or child.suffix.lower() != ".md":
                continue
            if child.name.startswith(".") or child.name.lower() in _INTERNAL_FLAT_SKILLS:
                continue
            raw = child.read_text(encoding="utf-8", errors="replace")
            name, desc, _ = _parse_frontmatter(raw, fallback_name=child.stem)
            key = name.lower()
            if key in seen_names:
                continue
            seen_names.add(key)
            enabled = key not in disabled
            if include_disabled or enabled:
                specs.append(
                    SkillSpec(
                        name=name,
                        description=desc,
                        rel_path=child.name,
                        is_package=False,
                        enabled=enabled,
                    )
                )

        return specs

    def get_skill(self, name: str, *, only_enabled: bool = False) -> SkillSpec | None:
        target = name.strip().lower()
        for s in self.list_skills(include_disabled=not only_enabled):
            if s.name.lower() == target:
                return s
        return None

    def read_raw(self, rel_path: str) -> str:
        target = (self.skills_dir / rel_path).resolve()
        if not str(target).startswith(str(self.skills_dir)) or not target.is_file():
            raise FileNotFoundError(f"Skill 文件不存在: {rel_path}")
        return target.read_text(encoding="utf-8", errors="replace")

    def read_body(self, name: str) -> str:
        spec = self.get_skill(name, only_enabled=False)
        if spec is None:
            raise FileNotFoundError(f"未找到技能: {name}")
        raw = self.read_raw(spec.rel_path)
        _, _, body = _parse_frontmatter(raw, fallback_name=spec.name)
        if spec.references:
            ref_list = "\n".join(f"- `skills/{r}`" for r in spec.references)
            body = f"{body.rstrip()}\n\n### 随技能附带的参考文件（按需用 read_file 读取）\n{ref_list}\n"
        return body

    def save_skill_content(self, rel_path: str, content: str) -> Path:
        clean = rel_path.replace("\\", "/").lstrip("/")
        if clean.lower().startswith("skills/"):
            clean = clean[len("skills/"):].lstrip("/")
        if not clean.lower().endswith(".md"):
            raise ValueError("仅支持保存 .md 技能文件")
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        target = (self.skills_dir / clean).resolve()
        if not str(target).startswith(str(self.skills_dir)):
            raise ValueError("非法技能路径")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def set_enabled(self, name: str, enabled: bool) -> SkillSpec:
        spec = self.get_skill(name, only_enabled=False)
        if spec is None:
            raise FileNotFoundError(f"未找到技能: {name}")
        disabled = self._load_disabled()
        key = spec.name.lower()
        if enabled:
            disabled.discard(key)
        else:
            disabled.add(key)
        self._save_disabled(disabled)
        spec.enabled = enabled
        return spec

    def parse_slash_command(self, user_input: str) -> tuple[SkillSpec | None, str]:
        """Match leading `/skill-name ...` against enabled skills."""
        m = _SLASH_CMD_RE.match(user_input or "")
        if not m:
            return None, user_input
        cmd_name = m.group(1)
        rest = (m.group(2) or "").strip()
        spec = self.get_skill(cmd_name, only_enabled=True)
        if spec is None:
            return None, user_input
        return spec, rest or f"请按 `{spec.name}` 技能规范对当前数据执行分析。"

    def render_catalog_lines(self, max_items: int = 20) -> list[str]:
        enabled = self.list_skills(include_disabled=False)[:max_items]
        if not enabled:
            return []
        lines: list[str] = []
        for s in enabled:
            lines.append(f"  - `{s.name}` (`skills/{s.rel_path}`): {s.description[:120]}")
        return lines

    def install_from_bytes(self, filename: str, raw_bytes: bytes) -> list[str]:
        """Install a flat .md skill or standard SKILL.md .zip package into skills/."""
        orig_name = Path(filename).name
        safe_name = re.sub(r"[^\w.\-\u4e00-\u9fff]+", "_", orig_name).strip("._")
        if not safe_name:
            raise ValueError("无效的技能文件名")
        ext = Path(safe_name).suffix.lower()
        self.skills_dir.mkdir(parents=True, exist_ok=True)

        if ext == ".md":
            text = raw_bytes.decode("utf-8", errors="replace")
            dest = (self.skills_dir / safe_name).resolve()
            if not str(dest).startswith(str(self.skills_dir)):
                raise ValueError("非法技能路径")
            dest.write_text(text, encoding="utf-8")
            name, _, _ = _parse_frontmatter(text, fallback_name=dest.stem)
            return [name]

        if ext == ".zip":
            if len(raw_bytes) > 15 * 1024 * 1024:
                raise ValueError("技能压缩包超过 15MB 限制")
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                infos = [
                    i for i in zf.infolist()
                    if not i.is_dir() and not i.filename.startswith("__MACOSX/") and not Path(i.filename).name.startswith("._")
                ]
                if not infos:
                    raise ValueError("压缩包为空")
                total_uncompressed = sum(i.file_size for i in infos)
                if total_uncompressed > 25 * 1024 * 1024:
                    raise ValueError("技能压缩包解压后超过 25MB 限制")

                # Locate SKILL.md inside zip
                skill_md_entries = [i for i in infos if Path(i.filename).name == "SKILL.md"]
                if not skill_md_entries:
                    raise ValueError("压缩包中未找到标准 SKILL.md 文件")

                installed: list[str] = []
                # Determine root prefix of each SKILL.md
                for sm in skill_md_entries[:5]:
                    parts = [p for p in Path(sm.filename).parts if p not in ("", ".")]
                    if any(p == ".." for p in parts):
                        raise ValueError("检测到不安全路径")
                    if len(parts) == 1:
                        # SKILL.md at zip root -> extract into skills/<zip_stem>/
                        pkg_dir_name = re.sub(r"[^\w.\-]+", "-", Path(safe_name).stem).strip("-.") or "custom-skill"
                        prefix_parts: list[str] = []
                    else:
                        pkg_dir_name = re.sub(r"[^\w.\-]+", "-", parts[-2]).strip("-.") or "custom-skill"
                        prefix_parts = parts[:-1]

                    pkg_root = (self.skills_dir / pkg_dir_name).resolve()
                    if not str(pkg_root).startswith(str(self.skills_dir)):
                        raise ValueError("非法技能目录")

                    for info in infos:
                        iparts = [p for p in Path(info.filename).parts if p not in ("", ".")]
                        if any(p == ".." for p in iparts):
                            raise ValueError("检测到不安全路径")
                        if prefix_parts:
                            if iparts[:len(prefix_parts)] != prefix_parts:
                                continue
                            rel_parts = iparts[len(prefix_parts):]
                        else:
                            rel_parts = iparts
                        if not rel_parts:
                            continue
                        dest = (pkg_root / Path(*rel_parts)).resolve()
                        if not str(dest).startswith(str(pkg_root)):
                            raise ValueError("检测到路径穿越")
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(zf.read(info.filename))

                    raw_md = (pkg_root / "SKILL.md").read_text(encoding="utf-8", errors="replace")
                    sname, _, _ = _parse_frontmatter(raw_md, fallback_name=pkg_dir_name)
                    installed.append(sname)
                return installed

        raise ValueError("仅支持安装 .md 或包含 SKILL.md 的 .zip 技能包")
