"""OntologyStore: single source of truth for draft validation, merge-on-write, and human certification."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ..data.sql_guard import validate_readonly_sql
_SECRET_NAME_RE = re.compile(
    r"(?i)(^\.env(\..*)?$|\.env$|secret|credential|^id_rsa|\.pem$|\.key$|\.p12$|\.pfx$)"
)


def _is_within(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
        return True
    except ValueError:
        return False


def _is_secret_name(path: Path) -> bool:
    return bool(_SECRET_NAME_RE.search(path.name))

_TABLE_DRAFT_RE = re.compile(r"(?:^|/)ontology/drafts/table_(.+)\.ya?ml$", re.IGNORECASE)
_METRIC_DRAFT_RE = re.compile(r"(?:^|/)ontology/drafts/metric_(.+)\.ya?ml$", re.IGNORECASE)
_SQL_STARTER_RE = re.compile(r"^\s*(?:select|with|delete|drop|insert|update|alter|create|truncate)\b", re.IGNORECASE)


class OntologyValidationError(ValueError):
    """Raised when an ontology YAML document fails schema, SQL, or governance invariants."""


def _compute_schema_fingerprint(columns: list[str]) -> str:
    norm = sorted({str(c).strip().lower() for c in columns if str(c).strip()})
    return hashlib.sha256("|".join(norm).encode("utf-8")).hexdigest()[:16]


def _dedup_str_list(items: list[Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        s = str(it).strip()
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _merge_relationships(old_rels: Any, new_rels: Any) -> list[Any]:
    merged: list[Any] = []
    seen: set[str] = set()
    for src in (old_rels or [], new_rels or []):
        if not isinstance(src, list):
            continue
        for item in src:
            if isinstance(item, dict):
                sig = f"{str(item.get('target', '')).strip().lower()}|{str(item.get('on', '')).strip().lower()}"
            else:
                sig = str(item).strip().lower()
            if sig and sig not in seen:
                seen.add(sig)
                merged.append(item)
    return merged


def _merge_metrics(old_metrics: Any, new_metrics: Any) -> list[Any]:
    by_name: dict[str, Any] = {}
    order: list[str] = []
    for src in (old_metrics or [], new_metrics or []):
        if not isinstance(src, list):
            continue
        for item in src:
            if isinstance(item, dict):
                key = str(item.get("name") or item.get("metric") or "").strip().lower() or str(item)
            else:
                key = str(item).strip().lower()
            if key not in by_name:
                order.append(key)
            by_name[key] = item
    return [by_name[k] for k in order]


def merge_draft_dicts(existing: dict[str, Any], incoming: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Monotonically merge an incoming draft with an existing draft so lessons/synonyms/relationships are never lost."""
    merged = dict(existing)
    for k, v in incoming.items():
        if v is not None:
            merged[k] = v

    # Preserve status as draft
    merged["status"] = "draft"

    # Columns: keep existing column descriptions unless explicitly overwritten by incoming
    if isinstance(existing.get("columns"), dict) and isinstance(incoming.get("columns"), dict):
        cols = dict(existing["columns"])
        cols.update(incoming["columns"])
        merged["columns"] = cols

    # Lessons: monotonic union (never lose prior pitfalls)
    old_lessons = existing.get("lessons") if isinstance(existing.get("lessons"), list) else []
    new_lessons = incoming.get("lessons") if isinstance(incoming.get("lessons"), list) else []
    merged_lessons = _dedup_str_list(old_lessons + new_lessons)
    if merged_lessons:
        merged["lessons"] = merged_lessons

    # Synonyms: monotonic union
    old_syn = existing.get("synonyms") if isinstance(existing.get("synonyms"), list) else []
    new_syn = incoming.get("synonyms") if isinstance(incoming.get("synonyms"), list) else []
    merged_syn = _dedup_str_list(old_syn + new_syn)
    if merged_syn:
        merged["synonyms"] = merged_syn

    # Tables list (for metric_*.yaml): monotonic union
    if isinstance(existing.get("tables"), list) or isinstance(incoming.get("tables"), list):
        old_tbls = existing.get("tables") if isinstance(existing.get("tables"), list) else []
        new_tbls = incoming.get("tables") if isinstance(incoming.get("tables"), list) else []
        merged["tables"] = _dedup_str_list(old_tbls + new_tbls)

    # Relationships & inline metrics
    if existing.get("relationships") or incoming.get("relationships"):
        merged["relationships"] = _merge_relationships(existing.get("relationships"), incoming.get("relationships"))
    if existing.get("metrics") or incoming.get("metrics"):
        merged["metrics"] = _merge_metrics(existing.get("metrics"), incoming.get("metrics"))

    stats = {
        "lessons_preserved": max(0, len(merged_lessons) - len(_dedup_str_list(new_lessons))),
        "total_lessons": len(merged_lessons),
    }
    return merged, stats


class OntologyStore:
    """Single source of truth managing L1 drafts and L2 certified ontology lifecycle."""

    def __init__(self, ontology_root: Path, dialect: str = "duckdb"):
        self.root = ontology_root.resolve()
        self.drafts_dir = self.root / "drafts"
        self.certified_dir = self.root / "certified"
        self.dialect = dialect

    def validate_draft_yaml(self, rel_path: str, raw_content: str) -> dict[str, Any]:
        """Validate draft YAML syntax, required fields, and SQL safety of formula_hint."""
        norm = rel_path.replace("\\", "/").lstrip("./")
        is_tbl = bool(_TABLE_DRAFT_RE.search(norm))
        is_met = bool(_METRIC_DRAFT_RE.search(norm))

        try:
            parsed = yaml.safe_load(raw_content)
        except Exception as exc:
            raise OntologyValidationError(f"本体草稿 YAML 语法校验失败：{exc}。请修正为合法 YAML 后重写。") from exc

        if not isinstance(parsed, dict):
            raise OntologyValidationError("本体草稿格式校验失败：顶层必须为 YAML 键值对（mapping）。")

        if is_tbl or is_met:
            missing: list[str] = []
            if parsed.get("status") != "draft":
                missing.append("status: draft")
            if is_tbl:
                for key in ("table", "columns", "synonyms", "lessons"):
                    if not parsed.get(key):
                        missing.append(key)
            elif is_met:
                for key in ("metric", "tables", "lessons"):
                    if not parsed.get(key):
                        missing.append(key)
            if missing:
                raise OntologyValidationError(
                    f"本体草稿缺少必填字段：{', '.join(missing)}。"
                    "请补齐（含至少 1 条经数据验证的 `lessons` 经验）后再写入。"
                )

        # Validate SQL formula_hint if it looks like a SQL statement (blocks write/invalid SQL in ontology)
        formula = parsed.get("formula_hint")
        if isinstance(formula, str) and formula.strip() and _SQL_STARTER_RE.match(formula.strip()):
            guard = validate_readonly_sql(formula.strip(), dialect=self.dialect)
            if not guard.ok:
                raise OntologyValidationError(
                    f"本体草稿 formula_hint SQL 校验失败：{guard.error}。请修正为合法只读 SQL 后重写。"
                )

        return parsed

    def upsert_draft(
        self,
        rel_path: str,
        raw_content: str,
        overwrite: bool = True,
    ) -> tuple[Path, dict[str, Any]]:
        """Validate and monotonically merge-write a draft YAML under ontology/drafts/."""
        norm = rel_path.replace("\\", "/").lstrip("./")
        if not norm.lower().startswith("ontology/drafts/"):
            raise OntologyValidationError("Agent 仅允许写入 ontology/drafts/ 下的草稿本体")
        rel = norm[len("ontology/drafts/") :].lstrip("/")
        if not rel or ".." in Path(rel).parts:
            raise OntologyValidationError(f"非法本体草稿路径: {rel_path}")

        self.drafts_dir.mkdir(parents=True, exist_ok=True)
        target = (self.drafts_dir / rel).resolve(strict=False)
        if not _is_within(self.drafts_dir, target) or target == self.drafts_dir:
            raise OntologyValidationError(f"拒绝写入：目标越出 ontology/drafts/: {rel_path}")
        if _is_secret_name(target):
            raise OntologyValidationError(f"拒绝写入机密文件名: {target.name}")

        parsed = self.validate_draft_yaml(norm, raw_content)

        existed = target.exists() and target.is_file()
        if existed and not overwrite:
            raise OntologyValidationError(f"文件已存在且 overwrite=false: {rel_path}")

        merge_stats = {"lessons_preserved": 0, "total_lessons": len(parsed.get("lessons") or [])}
        final_doc = parsed
        if existed:
            try:
                old_doc = yaml.safe_load(target.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(old_doc, dict):
                    if str(old_doc.get("status", "")).strip().lower() in {"reviewed", "certified"}:
                        raise OntologyValidationError(f"拒绝覆盖：{norm} 包含 reviewed/certified 状态条目")
                    final_doc, merge_stats = merge_draft_dicts(old_doc, parsed)
            except OntologyValidationError:
                raise
            except Exception:
                final_doc = parsed

        dumped = yaml.safe_dump(final_doc, allow_unicode=True, sort_keys=False, width=120)
        target.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(target), flags, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(dumped)

        return target, {
            "path": f"ontology/drafts/{target.relative_to(self.drafts_dir).as_posix()}",
            "overwritten": existed,
            "merged": existed,
            **merge_stats,
        }

    def save_human_edit(self, rel_path: str, raw_content: str) -> Path:
        """Human governance edit for drafts/ or certified/ via Web UI or CLI."""
        norm = rel_path.replace("\\", "/").lstrip("/")
        if norm.lower().startswith("ontology/"):
            norm = norm[len("ontology/") :].lstrip("/")
        if not (norm.startswith("drafts/") or norm.startswith("certified/")):
            raise OntologyValidationError("仅允许编辑 drafts/ 或 certified/ 下的本体文件")
        if ".." in Path(norm).parts:
            raise OntologyValidationError(f"非法路径: {rel_path}")

        # Validate YAML syntax on .yaml/.yml
        if Path(norm).suffix.lower() in {".yaml", ".yml"}:
            try:
                parsed = yaml.safe_load(raw_content)
            except Exception as exc:
                raise OntologyValidationError(f"YAML 语法错误: {exc}") from exc
            if not isinstance(parsed, dict):
                raise OntologyValidationError("YAML 顶层必须为键值对（mapping）")

        target = (self.root / norm).resolve(strict=False)
        if not _is_within(self.root, target) or _is_secret_name(target):
            raise OntologyValidationError(f"拒绝写入路径: {rel_path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(raw_content, encoding="utf-8", newline="\n")
        return target

    def promote_to_certified(
        self,
        draft_rel_path: str,
        edited_content: str | None = None,
        physical_columns: list[str] | None = None,
    ) -> tuple[Path, dict[str, Any]]:
        """Promote a draft ontology file to immutable certified/ with timestamp and schema fingerprint."""
        norm = draft_rel_path.replace("\\", "/").lstrip("/")
        if norm.lower().startswith("ontology/"):
            norm = norm[len("ontology/") :].lstrip("/")
        if not norm.startswith("drafts/"):
            raise OntologyValidationError("仅支持将 drafts/ 下的草稿认证为正式本体")
        if ".." in Path(norm).parts:
            raise OntologyValidationError(f"非法路径: {draft_rel_path}")

        src = (self.root / norm).resolve(strict=False)
        if not _is_within(self.drafts_dir, src) or not src.is_file():
            raise FileNotFoundError(f"草稿文件不存在: {draft_rel_path}")

        raw = edited_content if edited_content is not None else src.read_text(encoding="utf-8", errors="replace")
        try:
            doc = yaml.safe_load(raw)
        except Exception as exc:
            raise OntologyValidationError(f"YAML 语法错误，无法认证: {exc}") from exc
        if not isinstance(doc, dict):
            raise OntologyValidationError("YAML 顶层必须为键值对（mapping）")

        doc["status"] = "certified"
        doc["certified_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if physical_columns:
            doc["schema_fingerprint"] = _compute_schema_fingerprint(physical_columns)

        rel_sub = src.relative_to(self.drafts_dir)
        self.certified_dir.mkdir(parents=True, exist_ok=True)
        dest = (self.certified_dir / rel_sub).resolve(strict=False)
        if not _is_within(self.certified_dir, dest):
            raise OntologyValidationError("认证目标路径越界")
        dest.parent.mkdir(parents=True, exist_ok=True)

        dumped = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120)
        dest.write_text(dumped, encoding="utf-8", newline="\n")
        src.unlink(missing_ok=True)

        cert_rel = f"certified/{dest.relative_to(self.certified_dir).as_posix()}"
        return dest, {
            "path": f"ontology/{cert_rel}",
            "certified_path": cert_rel,
            "status": "certified",
            "certified_at": doc["certified_at"],
            "schema_fingerprint": doc.get("schema_fingerprint"),
        }
