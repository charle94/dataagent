"""Excel I/O helpers supporting password-protected workbooks and styled .xlsx export."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any


class ExcelPasswordError(ValueError):
    """Raised when an encrypted Excel file lacks a password or decryption fails."""


def is_encrypted_excel(path: Path) -> bool:
    """Return True if path is an OLE2-encrypted Office workbook (password-protected)."""
    try:
        import msoffcrypto  # type: ignore
    except ImportError:
        # Fallback: check OLE2 magic header for .xlsx (standard unencrypted .xlsx starts with PK\x03\x04)
        try:
            head = path.read_bytes()[:8]
            return head == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" and path.suffix.lower() in {".xlsx", ".xlsm"}
        except OSError:
            return False

    try:
        with path.open("rb") as f:
            office = msoffcrypto.OfficeFile(f)
            return bool(office.is_encrypted())
    except Exception:
        return False


def open_excel_stream(path: Path, password: str | None = None) -> io.BytesIO:
    """Return an in-memory BytesIO stream for normal or password-protected Excel files."""
    if not path.is_file():
        raise FileNotFoundError(f"Excel 文件不存在: {path.name}")

    encrypted = is_encrypted_excel(path)
    if not encrypted:
        return io.BytesIO(path.read_bytes())

    if not password:
        raise ExcelPasswordError(
            f"Excel 文件 `{path.name}` 已加密，请提供打开密码（password 参数）后再读取。"
        )

    try:
        import msoffcrypto  # type: ignore
    except ImportError as exc:
        raise RuntimeError("缺少依赖 `msoffcrypto-tool`，无法解密带密码的 Excel 文件。") from exc

    decrypted = io.BytesIO()
    try:
        with path.open("rb") as f:
            office = msoffcrypto.OfficeFile(f)
            office.load_key(password=password)
            office.decrypt(decrypted)
    except Exception as exc:
        raise ExcelPasswordError(f"Excel 文件 `{path.name}` 密码错误或加密格式不受支持: {exc}") from exc

    decrypted.seek(0)
    return decrypted


def list_excel_sheets(path: Path, password: str | None = None) -> list[str]:
    """List sheet names of a normal or password-protected Excel file."""
    import openpyxl  # type: ignore

    stream = open_excel_stream(path, password=password)
    wb = openpyxl.load_workbook(stream, read_only=True, data_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def read_excel_df(
    path: Path,
    password: str | None = None,
    sheet_name: str | int | list[str | int] | None = 0,
    **kwargs: Any,
) -> Any:
    """Read a normal or password-protected Excel workbook into a pandas DataFrame (or dict of DataFrames)."""
    import pandas as pd  # type: ignore

    stream = open_excel_stream(path, password=password)
    kwargs.setdefault("engine", "openpyxl")
    return pd.read_excel(stream, sheet_name=sheet_name, **kwargs)


def _write_sheet(ws: Any, columns: list[str], rows: list[list[Any]]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill  # type: ignore
    from openpyxl.utils import get_column_letter  # type: ignore

    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=10)
    header_align = Alignment(horizontal="center", vertical="center")

    ws.append([str(c) for c in columns])
    for col_idx in range(1, len(columns) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align

    col_widths = [len(str(c)) for c in columns]
    for row in rows:
        clean_row: list[Any] = []
        for idx, val in enumerate(row):
            # Convert pandas NA/NaN/Timestamp cleanly for openpyxl
            if val is None:
                clean_val: Any = None
            elif hasattr(val, "item") and callable(getattr(val, "item")):
                try:
                    clean_val = val.item()
                except Exception:
                    clean_val = str(val)
            else:
                clean_val = val
            if isinstance(clean_val, float) and clean_val != clean_val:  # NaN
                clean_val = None
            clean_row.append(clean_val)
            if idx < len(col_widths) and clean_val is not None:
                col_widths[idx] = max(col_widths[idx], min(len(str(clean_val)), 48))
        ws.append(clean_row)

    ws.freeze_panes = "A2"
    for idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = max(10, min(width + 4, 52))


def _coerce_table(obj: Any, index: bool = False) -> tuple[list[str], list[list[Any]]]:
    if isinstance(obj, tuple) and len(obj) == 2:
        cols, rows = obj
        return [str(c) for c in cols], [list(r) for r in rows]
    # pandas DataFrame duck-typing
    if hasattr(obj, "columns") and hasattr(obj, "to_numpy"):
        df = obj.reset_index() if index else obj
        cols = [str(c) for c in df.columns]
        rows = df.values.tolist()
        return cols, rows
    if isinstance(obj, list) and obj and isinstance(obj[0], dict):
        cols = list(dict.fromkeys(k for item in obj for k in item.keys()))
        rows = [[item.get(c) for c in cols] for item in obj]
        return [str(c) for c in cols], rows
    raise TypeError(f"不支持写入 Excel 的数据类型: {type(obj).__name__}")


def write_excel_file(
    data: Any,
    dest: Path,
    sheet_name: str = "Result",
    index: bool = False,
) -> Path:
    """Write a DataFrame, dict[sheet_name, DataFrame], list[dict], or (columns, rows) to styled .xlsx."""
    import openpyxl  # type: ignore

    if dest.suffix.lower() != ".xlsx":
        dest = dest.with_suffix(".xlsx")
    dest.parent.mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    if isinstance(data, dict):
        first = True
        for raw_name, tbl in data.items():
            safe_name = str(raw_name)[:31].replace("/", "_").replace("\\", "_").replace(":", "_") or "Sheet"
            ws = wb.active if first else wb.create_sheet(title=safe_name)
            ws.title = safe_name
            first = False
            cols, rows = _coerce_table(tbl, index=index)
            _write_sheet(ws, cols, rows)
    else:
        ws = wb.active
        ws.title = str(sheet_name)[:31] or "Result"
        cols, rows = _coerce_table(data, index=index)
        _write_sheet(ws, cols, rows)

    try:
        wb.save(str(dest))
        return dest
    except PermissionError:
        # On Windows, if target .xlsx is open in Excel, auto-save to _v2, _v3... instead of failing
        stem = dest.stem
        for ver in range(2, 20):
            alt = dest.with_name(f"{stem}_v{ver}{dest.suffix}")
            try:
                wb.save(str(alt))
                return alt
            except PermissionError:
                continue
        raise
