"""打免安装单文件 exe + 便携 ZIP。

前提：本机已把 PyInstaller 装到 .build/pylibs（见 build() 里的 pip 说明）。
产物：dist/GamePerfMonitor-<版本>-win64.zip
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANALYZER = ROOT / "analyzer"
BUILD = ROOT / ".build"
DIST = ROOT / "dist"
PYLIBS = BUILD / "pylibs"
APP_NAME = "GamePerfMonitor"


def _version() -> str:
    sys.path.insert(0, str(ANALYZER))
    from gameperf import __version__
    return __version__


def build_exe(version: str, onefile: bool = False) -> Path:
    """默认 onedir：启动时不需要把自身解压到 TEMP，启动更快、对权限更宽容。
    onefile 只是打包成单个 exe 好看，代价是每次启动都要解压一遍。"""
    exe = (DIST / (APP_NAME + ".exe") if onefile
           else DIST / APP_NAME / (APP_NAME + ".exe"))
    bundle_dir = DIST / APP_NAME
    if bundle_dir.exists():
        shutil.rmtree(bundle_dir)
    if (DIST / (APP_NAME + ".exe")).exists():
        (DIST / (APP_NAME + ".exe")).unlink()
    env = dict(os.environ)
    if PYLIBS.exists():                      # 也支持装到工作区里的 --target 方式
        env["PYTHONPATH"] = str(PYLIBS)
    env["TEMP"] = env["TMP"] = str(BUILD / "tmp")
    Path(env["TEMP"]).mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile" if onefile else "--onedir",
        "--console", "--noconfirm", "--clean",
        "--name", APP_NAME,
        "--paths", str(ANALYZER),
        "--add-data", f"{ROOT / 'dashboard'};dashboard",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD / "spec"),
        str(ROOT / "packaging" / "entry.py"),
    ]
    print("$ " + " ".join(cmd))
    proc = subprocess.run(cmd, env=env, cwd=str(ROOT), capture_output=False)
    if proc.returncode != 0 or not exe.exists():
        raise SystemExit(f"PyInstaller 失败（exit {proc.returncode}）")
    total = sum(p.stat().st_size for p in bundle_dir.rglob("*") if p.is_file())
    print(f"exe {exe.stat().st_size / 1024 / 1024:.1f} MB（整包 {total / 1024 / 1024:.1f} MB）")
    return exe


def make_samples(version: str) -> Path:
    """随包带一份采集样本与一份已渲染的报告样本：不用跑程序就能看到效果。"""
    samples = BUILD / "samples"
    if samples.exists():
        shutil.rmtree(samples)
    samples.mkdir(parents=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ANALYZER)
    env["PYTHONIOENCODING"] = "utf-8"
    env["TEMP"] = env["TMP"] = str(BUILD / "tmp")
    subprocess.run([sys.executable, "-m", "gameperf", "demo", "-o", str(samples)],
                   env=env, cwd=str(ANALYZER), check=True)
    # 面板改名，文件本身是自包含的
    rendered = samples / "dashboard.html"
    if rendered.exists():
        rendered.rename(samples / "dashboard_sample.html")
    for junk in ("demo_ground_truth.json",):
        (samples / junk).unlink(missing_ok=True)
    return samples


def package(exe: Path, samples: Path, version: str) -> Path:
    DIST.mkdir(parents=True, exist_ok=True)
    stage = BUILD / "stage" / APP_NAME
    if stage.exists():
        shutil.rmtree(stage)
    stage.parent.mkdir(parents=True, exist_ok=True)
    if exe.parent.name == APP_NAME:      # onedir：整个目录一起发
        shutil.copytree(exe.parent, stage)
    else:
        stage.mkdir(parents=True)
        shutil.copy2(exe, stage / exe.name)
    # 带 BOM 写出去：老版记事本/写字板按系统代码页读无 BOM 的 UTF-8 会显示乱码
    (stage / "使用说明.txt").write_text(
        (ROOT / "packaging" / "使用说明.txt").read_text(encoding="utf-8"),
        encoding="utf-8-sig")
    shutil.copytree(samples, stage / "samples")
    zip_path = DIST / f"{APP_NAME}-{version}-win64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(stage.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(stage.parent))
    print(f"便携包 {zip_path}  {zip_path.stat().st_size / 1024 / 1024:.1f} MB")
    return zip_path


def main() -> int:
    version = _version()
    onefile = "--onefile" in sys.argv
    print(f"== 打包 GamePerf Monitor {version}（{'单文件' if onefile else 'onedir'}）==")
    if importlib.util.find_spec("PyInstaller") is None:
        print("缺少 PyInstaller，先安装：")
        print("  python -m pip install pyinstaller")
        return 2
    exe = build_exe(version, onefile=onefile)
    samples = make_samples(version)
    package(exe, samples, version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
