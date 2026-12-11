"""Build a zero-install Windows 10 x64 portable bundle with embedded Python 3.11 + JDBC deps."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.11.9"
PYTHON_EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"

BINARY_PACKAGES = [
    "duckdb>=1.1.0",
    "sqlglot>=25.0.0",
    "pyyaml>=6.0",
    "httpx>=0.23",
    "pydantic>=2.0",
    "click>=8.1",
    "rich>=13.0",
    "JPype1>=1.5.0,<1.6.0",
    "starlette>=0.38.0",
    "uvicorn>=0.30.0",
    "numpy>=1.26.0,<3.0",
    "pandas>=2.1.0",
    "scipy>=1.11.0",
    "scikit-learn>=1.4.0",
    "openpyxl>=3.1.0",
    "msoffcrypto-tool>=5.4.0",
    "matplotlib>=3.8.0",
]


def download_file(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as f:
        shutil.copyfileobj(resp, f)


def unpack_wheel(whl: Path, site_packages: Path) -> None:
    with zipfile.ZipFile(whl, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            # Skip .data/scripts etc. except purelib/platlib
            parts = Path(member.filename).parts
            if len(parts) >= 2 and parts[0].endswith(".data"):
                if parts[1] in ("purelib", "platlib"):
                    rel = Path(*parts[2:])
                else:
                    continue
            else:
                rel = Path(member.filename)
            target = site_packages / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)


def unpack_jaydebeapi_sdist(tar_path: Path, site_packages: Path) -> None:
    with tarfile.open(tar_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            parts = Path(member.name).parts
            if "jaydebeapi" in parts:
                idx = parts.index("jaydebeapi")
                rel = Path(*parts[idx:])
                target = site_packages / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                f = tf.extractfile(member)
                if f is not None:
                    with f, target.open("wb") as dst:
                        shutil.copyfileobj(f, dst)


def build_bundle(out_zip: Path) -> None:
    stage = ROOT / "dist" / "dataagent-win10-portable"
    wheels_tmp = ROOT / "dist" / "_win10_wheels"
    if stage.exists():
        shutil.rmtree(stage)
    if wheels_tmp.exists():
        shutil.rmtree(wheels_tmp)
    stage.mkdir(parents=True)
    wheels_tmp.mkdir(parents=True)

    # 1. Download & extract Python 3.11.9 Windows x64 Embeddable
    py_zip = wheels_tmp / f"python-{PYTHON_VERSION}-embed-amd64.zip"
    print(f"Downloading {PYTHON_EMBED_URL} ...")
    download_file(PYTHON_EMBED_URL, py_zip)
    py_dir = stage / "python"
    py_dir.mkdir()
    with zipfile.ZipFile(py_zip, "r") as zf:
        zf.extractall(py_dir)

    site_packages = py_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)

    # 2. Download Windows x64 Python 3.11 wheels
    print("Downloading win_amd64 Python 3.11 wheels (including JPype1)...")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--dest",
            str(wheels_tmp),
            "--platform",
            "win_amd64",
            "--python-version",
            "311",
            "--only-binary=:all:",
            *BINARY_PACKAGES,
        ],
        check=True,
    )
    # Download JayDeBeApi (pure Python sdist/wheel, no binary deps)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--dest",
            str(wheels_tmp),
            "--no-deps",
            "JayDeBeApi>=1.2.3",
        ],
        check=True,
    )

    for whl in sorted(wheels_tmp.glob("*.whl")):
        unpack_wheel(whl, site_packages)
    for tgz in sorted(wheels_tmp.glob("JayDeBeApi*.tar.gz")):
        unpack_jaydebeapi_sdist(tgz, site_packages)

    # 3. Configure python311._pth so embedded Python sees site-packages and ../src
    pth_file = py_dir / "python311._pth"
    pth_file.write_text(
        "python311.zip\r\n"
        ".\r\n"
        "Lib\\site-packages\r\n"
        "..\\src\r\n"
        "import site\r\n",
        encoding="utf-8",
    )

    # 4. Copy project source, skills, examples, and create clean workspace dirs
    shutil.copytree(ROOT / "src", stage / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "skills", stage / "skills")
    shutil.copy2(ROOT / "README.md", stage / "README.md")
    shutil.copy2(ROOT / "pyproject.toml", stage / "pyproject.toml")

    for sub in ("data", "ontology/drafts", "ontology/certified", "history", "outputs", "drivers"):
        (stage / sub).mkdir(parents=True, exist_ok=True)
    if (ROOT / "examples" / "sample_data").is_dir():
        shutil.copytree(ROOT / "examples" / "sample_data", stage / "data" / "sample")
    if (ROOT / "examples" / "history_code").is_dir():
        for f in (ROOT / "examples" / "history_code").iterdir():
            if f.is_file():
                shutil.copy2(f, stage / "history" / f.name)

    (stage / "drivers" / "README.txt").write_text(
        "请将以下内网文件放到本目录：\n"
        "1. Impala JDBC 驱动 JAR（例如 ImpalaJDBC42.jar）\n"
        "2. Kerberos 配置文件 krb5.conf\n"
        "3. Kerberos 密钥文件 xxx.keytab\n"
        "放好后双击根目录的 1-初始化配置.bat 即可由助手自动完善 dataagent.yaml。\n",
        encoding="utf-8",
    )

    # Starter dataagent.yaml (zero secrets, ready for DeepSeek or local OpenAI-compat model)
    (stage / "dataagent.yaml").write_text(
        "project_dir: .\n"
        "ontology_dir: ontology\n"
        "history_dir: history\n"
        "skills_dir: skills\n"
        "outputs_dir: outputs\n"
        "sessions_dir: .dataagent/sessions\n"
        "java_home: null\n"
        "model:\n"
        "  base_url: https://api.deepseek.com\n"
        "  api_key_env: DEEPSEEK_API_KEY\n"
        "  api_key: null\n"
        "  model: deepseek-flash\n"
        "  temperature: 0.1\n"
        "  max_tokens: 16384\n"
        "  timeout_seconds: 300.0\n"
        "  stream: true\n"
        "  provider_style: deepseek\n"
        "  thinking_enabled: true\n"
        "  reasoning_effort: max\n"
        "sources:\n"
        "  - type: files\n"
        "    paths:\n"
        "      - data/sample\n",
        encoding="utf-8",
    )

    # 5. Create 3 one-click Windows 10 .bat launchers (UTF-8 console)
    (stage / "1-初始化配置.bat").write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python\\python.exe\" -m dataagent.cli setup --project \"%~dp0.\"\r\n"
        "pause\r\n",
        encoding="utf-8",
    )
    (stage / "2-测试数据源连接.bat").write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python\\python.exe\" -m dataagent.cli check-source --project \"%~dp0.\"\r\n"
        "pause\r\n",
        encoding="utf-8",
    )
    (stage / "3-启动数据问答.bat").write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python\\python.exe\" -m dataagent.cli chat --project \"%~dp0.\"\r\n"
        "pause\r\n",
        encoding="utf-8",
    )

    (stage / "4-启动Web对话界面.bat").write_text(
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "cd /d \"%~dp0\"\r\n"
        "\"%~dp0python\\python.exe\" -m dataagent.cli web --project \"%~dp0.\" --host 127.0.0.1 --port 8765\r\n"
        "pause\r\n",
        encoding="utf-8",
    )

    # 6. Zip into final deliverable
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                rel = p.relative_to(stage.parent)
                zf.write(p, rel.as_posix())

    shutil.rmtree(wheels_tmp)
    print(f"Built portable Windows 10 bundle: {out_zip} ({out_zip.stat().st_size / (1024 * 1024):.2f} MB)")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else (ROOT / "dist" / "dataagent-win10-portable.zip")
    build_bundle(target)
