"""Strict path confinement, secret filtering, and certified-ontology write protection."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

READABLE_SUFFIXES = {
    ".sql",
    ".py",
    ".ipynb",
    ".txt",
    ".md",
    ".hql",
    ".hive",
    ".yaml",
    ".yml",
    ".json",
    ".csv",
}
WRITABLE_SUFFIXES = {".yaml", ".yml", ".md", ".txt", ".csv", ".json", ".sql"}

_SECRET_NAME_RE = re.compile(
    r"(?i)(^\.env(\..*)?$|\.env$|secret|credential|^id_rsa|\.pem$|\.key$|\.p12$|\.pfx$)"
)
_SECRET_ASSIGN_RE = re.compile(
    r'(?i)((?:api[_-]?key|apikey|secret|token|password|passwd|authorization)"?\s*[:=]\s*"?)([^"\'\s,}]{6,})'
)
_SECRET_TOKEN_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}")
_CERTIFIED_YAML_RE = re.compile(r"(?im)^\s*status\s*:\s*(?:reviewed|certified)\s*$")


class SandboxError(ValueError):
    """Raised when a path or write operation violates confinement rules."""


@dataclass(frozen=True)
class NamedRoot:
    label: str
    path: Path  # always resolved


def is_within(root: Path, target: Path) -> bool:
    return target.is_relative_to(root)


def is_secret_name(p: Path) -> bool:
    return bool(_SECRET_NAME_RE.search(p.name))


def mask_secrets(text: str) -> str:
    text = _SECRET_ASSIGN_RE.sub(lambda m: m.group(1) + "***", text)
    text = _SECRET_TOKEN_RE.sub("sk-***", text)
    for env_key in ("DEEPSEEK_API_KEY", "DATAAGENT_API_KEY", "OPENAI_API_KEY", "IMPALA_PASSWORD"):
        val = os.environ.get(env_key)
        if val and len(val) >= 8:
            text = text.replace(val, "***")
    return text


def _clean_raw_path(raw: str | None) -> str:
    if raw is None or not str(raw).strip():
        raise SandboxError("path 不能为空")
    s = str(raw).strip().replace("\\", "/")
    if "\x00" in s:
        raise SandboxError("path 包含非法空字符")
    return s


def _looks_abs(s: str) -> bool:
    return Path(s).is_absolute() or bool(re.match(r"^[A-Za-z]:/", s)) or s.startswith("//")


def _split_prefix(s: str, labels: set[str]) -> tuple[str | None, str]:
    for label in labels:
        for sep in (":", "/"):
            prefix = label + sep
            if s.lower().startswith(prefix):
                rest = s[len(prefix) :].lstrip("/")
                return label, rest or "."
        if s.lower() == label:
            return label, "."
    return None, s


def resolve_read_path(raw: str, roots: list[NamedRoot]) -> tuple[NamedRoot, Path]:
    """Resolve a model-provided path strictly inside one of the named read roots."""
    s = _clean_raw_path(raw)
    if not roots:
        raise SandboxError("没有配置可读取目录")

    label_map = {r.label: r for r in roots}
    label, rest = _split_prefix(s, set(label_map))

    # Reject explicit '..' traversal components up front
    if ".." in Path(rest).parts:
        raise SandboxError(f"拒绝访问：路径中不允许包含 '..' 越界成分: {raw}")

    if label is not None:
        r = label_map[label]
        real = (r.path / rest).resolve(strict=False)
        if not is_within(r.path, real):
            raise SandboxError(f"拒绝访问：符号链接或路径越出 {label}/ 目录: {raw}")
        if not real.exists():
            raise SandboxError(f"路径不存在: {raw}")
        return r, real

    if _looks_abs(s):
        real = Path(s).resolve(strict=False)
        for r in roots:
            if is_within(r.path, real):
                if not real.exists():
                    raise SandboxError(f"路径不存在: {raw}")
                return r, real
        raise SandboxError(f"拒绝访问：绝对路径不在允许目录内: {raw}")

    for r in roots:
        real = (r.path / s).resolve(strict=False)
        if is_within(r.path, real) and real.exists():
            return r, real

    avail = ", ".join(f"{r.label}/" for r in roots)
    raise SandboxError(f"路径不存在: {raw}（可用目录前缀: {avail}）")


def resolve_write_path(
    raw: str,
    outputs_root: Path,
    drafts_root: Path,
) -> tuple[str, Path, Path]:
    """Resolve a writable target strictly inside outputs/ or ontology/drafts/."""
    s = _clean_raw_path(raw)
    if _looks_abs(s):
        raise SandboxError("拒绝写入：只允许相对路径，且必须位于 outputs/ 或 ontology/drafts/ 下")
    if ".." in Path(s).parts:
        raise SandboxError(f"拒绝写入：路径不允许包含 '..': {raw}")

    low = s.lower()
    if low.startswith("ontology/drafts/"):
        zone = "ontology/drafts"
        base = drafts_root.resolve()
        rel = s[len("ontology/drafts/") :].lstrip("/")
    elif low.startswith("outputs/"):
        zone = "outputs"
        base = outputs_root.resolve()
        rel = s[len("outputs/") :].lstrip("/")
    else:
        # Default shorthand writes to outputs/<path>
        if low.startswith("ontology/"):
            raise SandboxError("拒绝写入：ontology/ 下只允许写入 ontology/drafts/，禁止直接修改已审阅或认证本体")
        zone = "outputs"
        base = outputs_root.resolve()
        rel = s.lstrip("/")

    if not rel or rel == ".":
        raise SandboxError("拒绝写入：请指定具体文件名")

    target = (base / rel).resolve(strict=False)
    if not is_within(base, target) or target == base:
        raise SandboxError(f"拒绝写入：目标越出允许写入目录 ({zone}/): {raw}")

    # Check symlink safety on any existing parent directory
    cur = base
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            if not is_within(base, cur.resolve(strict=False)):
                raise SandboxError(f"拒绝写入：路径中包含指向目录外的符号链接: {raw}")

    if is_secret_name(target):
        raise SandboxError(f"拒绝写入机密文件名: {target.name}")

    suf = target.suffix.lower()
    if suf not in WRITABLE_SUFFIXES:
        raise SandboxError(f"拒绝写入不支持的文件后缀 {suf or '(无)'}，仅允许: {', '.join(sorted(WRITABLE_SUFFIXES))}")

    # Extra guard: never overwrite an existing file marked reviewed/certified
    if target.exists() and target.is_file() and suf in {".yaml", ".yml"}:
        try:
            existing = target.read_text(encoding="utf-8", errors="ignore")
            if _CERTIFIED_YAML_RE.search(existing):
                raise SandboxError(
                    f"拒绝覆盖：{zone}/{rel} 包含 reviewed 或 certified 状态条目，禁止自动覆盖"
                )
        except SandboxError:
            raise
        except OSError:
            pass

    return zone, base, target
