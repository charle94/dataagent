"""Sandboxed Python execution tool for ML/risk modeling, statistics, and encrypted Excel I/O."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import NamedRoot, mask_secrets

MAX_PYTHON_CODE_CHARS = 100_000
MAX_OUTPUT_CHARS = 16_000

# Blocked modules that enable shell execution, network access, or raw memory/FFI escapes
BLOCKED_MODULES = {
    "subprocess",
    "socket",
    "http",
    "urllib",
    "urllib3",
    "requests",
    "httpx",
    "aiohttp",
    "ftplib",
    "smtplib",
    "poplib",
    "imaplib",
    "telnetlib",
    "xmlrpc",
    "ctypes",
    "cffi",
    "webbrowser",
    "pty",
    "fcntl",
    "winreg",
    "msvcrt",
    "multiprocessing",
    "concurrent.futures.process",
    "jpype",
    "jaydebeapi",
}

BLOCKED_CALL_ATTRS = {
    ("os", "system"),
    ("os", "popen"),
    ("os", "spawnl"),
    ("os", "spawnle"),
    ("os", "spawnlp"),
    ("os", "spawnlpe"),
    ("os", "spawnv"),
    ("os", "spawnve"),
    ("os", "spawnvp"),
    ("os", "spawnvpe"),
    ("os", "execl"),
    ("os", "execle"),
    ("os", "execlp"),
    ("os", "execlpe"),
    ("os", "execv"),
    ("os", "execve"),
    ("os", "execvp"),
    ("os", "execvpe"),
    ("os", "fork"),
    ("os", "kill"),
    ("shutil", "rmtree"),
}

BLOCKED_BUILTINS = {"__import__", "eval", "exec", "compile"}

_SECRET_ENV_SUBSTRINGS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH")
_SAFE_ENV_ALLOWLIST = {
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "PYTHONPATH",
    "PYTHONIOENCODING",
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
}


@dataclass
class PythonRunResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    created_files: list[str] = field(default_factory=list)
    error: str | None = None


def check_python_safety(code: str) -> tuple[bool, str | None]:
    """Static AST check blocking shell/network/dangerous escapes before execution."""
    if not code or not code.strip():
        return False, "Python 代码不能为空"
    if len(code) > MAX_PYTHON_CODE_CHARS:
        return False, f"Python 代码超过 {MAX_PYTHON_CODE_CHARS} 字符上限"
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return False, f"Python 语法错误（第 {exc.lineno} 行）: {exc.msg}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in BLOCKED_MODULES or alias.name in BLOCKED_MODULES:
                    return False, f"安全拦截：禁止导入受限模块 `{alias.name}`（仅允许离线数据分析、建模与 Excel 处理）"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root_mod = mod.split(".")[0]
            if root_mod in BLOCKED_MODULES or mod in BLOCKED_MODULES:
                return False, f"安全拦截：禁止从受限模块 `{mod}` 导入"
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BLOCKED_BUILTINS:
                return False, f"安全拦截：禁止调用 `{node.func.id}()`"
            if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                pair = (node.func.value.id, node.func.attr)
                if pair in BLOCKED_CALL_ATTRS:
                    return False, f"安全拦截：禁止调用 `{pair[0]}.{pair[1]}()`"
    return True, None


def _build_sanitized_env(extra_pythonpath: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku in _SAFE_ENV_ALLOWLIST:
            env[k] = v
        elif not any(s in ku for s in _SECRET_ENV_SUBSTRINGS) and ku.startswith(("PYTHON", "MPL", "XDG_")):
            env[k] = v
    env["PYTHONIOENCODING"] = "utf-8"
    env["MPLBACKEND"] = "Agg"
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{extra_pythonpath}{os.pathsep}{prev_pp}" if prev_pp else str(extra_pythonpath)
    return env


def _snapshot_outputs(outputs_dir: Path) -> dict[str, float]:
    snap: dict[str, float] = {}
    if not outputs_dir.is_dir():
        return snap
    for p in outputs_dir.rglob("*"):
        if p.is_file() and "_cache" not in p.relative_to(outputs_dir).parts and not p.name.startswith("."):
            try:
                snap[p.relative_to(outputs_dir).as_posix()] = p.stat().st_mtime
            except OSError:
                pass
    return snap


_BOOTSTRAP_TEMPLATE = textwrap.dedent(
    """
    import json
    import sys
    from pathlib import Path

    _cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    OUTPUTS_DIR = Path(_cfg["outputs_dir"]).resolve()
    CACHE_DIR = Path(_cfg["cache_dir"]).resolve()
    _READ_ROOTS_RAW = _cfg["read_roots"]

    from dataagent.data.excel_io import (
        list_excel_sheets as _list_excel_sheets,
        read_excel_df as _read_excel_df,
        write_excel_file as _write_excel_file,
    )
    from dataagent.tools.sandbox import NamedRoot, SandboxError, is_within, resolve_read_path

    _READ_ROOTS = [NamedRoot(label=r["label"], path=Path(r["path"]).resolve()) for r in _READ_ROOTS_RAW]

    def _safe_output_path(filename: str) -> Path:
        raw = str(filename or "").strip().replace("\\\\", "/")
        if raw.lower().startswith("outputs/"):
            raw = raw[len("outputs/"):].lstrip("/")
        if not raw or ".." in Path(raw).parts or Path(raw).is_absolute():
            raise ValueError(f"输出路径必须为 outputs/ 下的相对路径: {filename}")
        dest = (OUTPUTS_DIR / raw).resolve(strict=False)
        if not is_within(OUTPUTS_DIR, dest) or dest == OUTPUTS_DIR:
            raise ValueError(f"拒绝写入 outputs/ 之外的路径: {filename}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        return dest

    def load_dataset(dataset_id: str):
        did = str(dataset_id).strip()
        if did.endswith(".csv"):
            did = did[:-4]
        p = (CACHE_DIR / f"{did}.csv").resolve()
        if not is_within(CACHE_DIR, p) or not p.is_file():
            raise FileNotFoundError(f"未找到缓存数据集 {dataset_id}（请先用 run_sql 查询并确认 dataset_id）")
        try:
            import pandas as pd
            return pd.read_csv(p)
        except Exception as _pd_err:
            import csv as _csv
            print(f"[load_dataset 降级提示] pandas 不可用（{_pd_err}），已自动以纯标准库 list[dict] 返回数据。", file=sys.stderr)
            with p.open("r", encoding="utf-8-sig", newline="") as _f:
                return list(_csv.DictReader(_f))

    def _resolve_excel_path(path: str) -> Path:
        _, real = resolve_read_path(path, _READ_ROOTS)
        return real

    def read_excel(path: str, password: str | None = None, sheet_name=0, **kwargs):
        real = _resolve_excel_path(path)
        return _read_excel_df(real, password=password, sheet_name=sheet_name, **kwargs)

    def list_excel_sheets(path: str, password: str | None = None) -> list[str]:
        real = _resolve_excel_path(path)
        return _list_excel_sheets(real, password=password)

    def save_excel(data, filename: str, sheet_name: str = "Result", index: bool = False) -> str:
        dest = _safe_output_path(filename)
        out = _write_excel_file(data, dest, sheet_name=sheet_name, index=index)
        return f"outputs/{out.relative_to(OUTPUTS_DIR).as_posix()}"

    def output_path(filename: str) -> Path:
        return _safe_output_path(filename)

    def save_csv(df, filename: str, index: bool = False) -> str:
        dest = _safe_output_path(filename)
        if dest.suffix.lower() != ".csv":
            dest = dest.with_suffix(".csv")
        df.to_csv(dest, index=index, encoding="utf-8-sig")
        return f"outputs/{dest.relative_to(OUTPUTS_DIR).as_posix()}"

    def save_fig(filename: str, fig=None, dpi: int = 150, **kwargs) -> str:
        import matplotlib.pyplot as plt
        dest = _safe_output_path(filename)
        if not dest.suffix:
            dest = dest.with_suffix(".png")
        kwargs.setdefault("bbox_inches", "tight")
        target = fig if fig is not None else plt.gcf()
        target.savefig(dest, dpi=dpi, **kwargs)
        return f"outputs/{dest.relative_to(OUTPUTS_DIR).as_posix()}"

    # Silence noisy matplotlib CJK font weight warnings & normalize redundant 'outputs/' prefix in plt.savefig
    try:
        import logging as _logging
        _logging.getLogger("matplotlib.font_manager").setLevel(_logging.ERROR)
        import matplotlib.figure as _mpl_fig
        _orig_savefig = _mpl_fig.Figure.savefig
        def _patched_savefig(self, fname, *args, **kwargs):
            if isinstance(fname, (str, Path)):
                s = str(fname).strip().replace(chr(92), "/")
                if s.lower().startswith("outputs/"):
                    fname = _safe_output_path(s)
            return _orig_savefig(self, fname, *args, **kwargs)
        _mpl_fig.Figure.savefig = _patched_savefig
    except Exception:
        pass

    # Fallback path normalization when running with cwd == OUTPUTS_DIR (e.g., Windows without symlink privilege)
    if Path.cwd().resolve() == OUTPUTS_DIR:
        try:
            import pandas as _pd
            _orig_read_csv = _pd.read_csv
            def _patched_read_csv(filepath_or_buffer, *args, **kwargs):
                if isinstance(filepath_or_buffer, (str, Path)):
                    s = str(filepath_or_buffer).strip().replace(chr(92), "/")
                    if s.lower().startswith("outputs/"):
                        filepath_or_buffer = _safe_output_path(s)
                return _orig_read_csv(filepath_or_buffer, *args, **kwargs)
            _pd.read_csv = _patched_read_csv
        except Exception:
            pass

    _user_code = Path(sys.argv[2]).read_text(encoding="utf-8")
    _ns = {
        "__name__": "__main__",
        "OUTPUTS_DIR": OUTPUTS_DIR,
        "CACHE_DIR": CACHE_DIR,
        "output_path": output_path,
        "load_dataset": load_dataset,
        "read_excel": read_excel,
        "list_excel_sheets": list_excel_sheets,
        "save_excel": save_excel,
        "save_csv": save_csv,
        "save_fig": save_fig,
    }
    exec(compile(_user_code, "<run_python>", "exec"), _ns, _ns)
    """
).strip()


def run_python_sandboxed(
    code: str,
    outputs_dir: Path,
    read_roots: list[NamedRoot],
    timeout_seconds: float = 60.0,
) -> PythonRunResult:
    """Execute Python code in an isolated, secret-free subprocess confined to workspace helpers."""
    safe, reason = check_python_safety(code)
    if not safe:
        return PythonRunResult(ok=False, error=reason)

    outputs_dir = outputs_dir.resolve()
    outputs_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = outputs_dir / "_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    before = _snapshot_outputs(outputs_dir)
    src_root = Path(__file__).resolve().parents[2]
    env = _build_sanitized_env(src_root)

    with tempfile.TemporaryDirectory(prefix="dataagent_py_") as tmp:
        tmp_path = Path(tmp)
        cfg_file = tmp_path / "cfg.json"
        boot_file = tmp_path / "boot.py"
        user_file = tmp_path / "user_script.py"

        cfg_payload = {
            "outputs_dir": str(outputs_dir),
            "cache_dir": str(cache_dir),
            "read_roots": [{"label": r.label, "path": str(r.path)} for r in read_roots],
        }
        cfg_file.write_text(json.dumps(cfg_payload, ensure_ascii=False), encoding="utf-8")
        boot_file.write_text(_BOOTSTRAP_TEMPLATE, encoding="utf-8")
        user_file.write_text(code, encoding="utf-8")

        # Mount a clean virtual workspace root with outputs/ -> outputs_dir so all 5 tools share
        # the exact same `outputs/...` relative path coordinate system without exposing project_dir.
        work_dir = tmp_path / "workspace"
        work_dir.mkdir(parents=True, exist_ok=True)
        run_cwd = outputs_dir
        mounted_workspace = False
        try:
            os.symlink(outputs_dir, work_dir / "outputs", target_is_directory=True)
            run_cwd = work_dir
            mounted_workspace = True
        except OSError:
            # On Windows without admin symlink privilege, a directory junction (mklink /J) needs ZERO admin rights
            if os.name == "nt":
                try:
                    junc = work_dir / "outputs"
                    mk = subprocess.run(
                        ["cmd", "/c", "mklink", "/J", str(junc), str(outputs_dir)],
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    if mk.returncode == 0 and junc.exists():
                        run_cwd = work_dir
                        mounted_workspace = True
                except Exception:
                    run_cwd = outputs_dir
            if not mounted_workspace:
                run_cwd = outputs_dir

        try:
            proc = subprocess.run(
                [sys.executable, str(boot_file), str(cfg_file), str(user_file)],
                cwd=str(run_cwd),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(5.0, float(timeout_seconds)),
            )
            # Collect any bare-filename artifacts written directly into workspace root into outputs_dir
            if mounted_workspace:
                for item in work_dir.iterdir():
                    if item.name == "outputs" or item.is_symlink() or not item.is_file():
                        continue
                    if item.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".pdf", ".csv", ".xlsx", ".xls", ".json", ".md", ".txt"}:
                        dest = outputs_dir / item.name
                        shutil.move(str(item), str(dest))
        except subprocess.TimeoutExpired:
            return PythonRunResult(
                ok=False,
                error=f"Python 执行超时（超过 {timeout_seconds:.0f} 秒）。请先在 SQL 中聚合/抽样减少数据量后再建模。",
            )
        except Exception as exc:
            return PythonRunResult(ok=False, error=f"Python 子进程启动失败: {exc}")

    after = _snapshot_outputs(outputs_dir)
    created = sorted(
        f"outputs/{rel}"
        for rel, mt in after.items()
        if rel not in before or mt > before[rel]
    )

    stdout = mask_secrets(proc.stdout or "")
    stderr = mask_secrets(proc.stderr or "")
    if len(stdout) > MAX_OUTPUT_CHARS:
        stdout = stdout[:MAX_OUTPUT_CHARS] + "\n…（stdout 超长已截断）"
    if len(stderr) > MAX_OUTPUT_CHARS:
        stderr = stderr[:MAX_OUTPUT_CHARS] + "\n…（stderr 超长已截断）"

    if proc.returncode != 0:
        err_msg = stderr.strip() or stdout.strip() or f"进程异常退出（returncode={proc.returncode}）"
        return PythonRunResult(
            ok=False,
            stdout=stdout,
            stderr=stderr,
            created_files=created,
            error=err_msg,
        )

    return PythonRunResult(
        ok=True,
        stdout=stdout,
        stderr=stderr,
        created_files=created,
    )
