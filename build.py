"""Build the Windows program:   python build.py
Result: dist\\Video Capture\\VideoCapture.exe  (+ ffmpeg\\, extension\\, HOW TO INSTALL.txt)
Zip the "Video Capture" folder to give it to someone."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parent
APP, BUILD, DIST = ROOT / "app", ROOT / "build", ROOT / "dist"
TARGET = DIST / "Video Capture"
sys.path.insert(0, str(APP))
# Installed on this PC for other things; onnxruntime / numpy only mention them, but PyInstaller would pack them
# (PyTorch with CUDA: gigabytes, and a build of many minutes - 2026-12-24)
NOT_OURS = ("torch", "torchvision", "torchaudio", "functorch", "sympy", "networkx", "lxml", "jinja2", "fsspec",
            "setuptools", "pkg_resources")


def make_icon(path: Path):
    os.environ["QT_QPA_PLATFORM"] = "windows"   # (off-screen Qt has no icon font: the tile came out without its camera)
    from PySide6.QtGui import QImageWriter
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    import theme
    if b"ico" not in [bytes(f) for f in QImageWriter.supportedImageFormats()]:
        raise SystemExit("Qt cannot write .ico files")
    if theme.icon_font_family() == "Segoe UI Symbol":
        raise SystemExit("the icon font isn't available - the app's icon would be an empty tile")
    theme.save_app_ico(path)
    theme.app_pixmap(256).save(str(path.with_suffix(".png")), "PNG")


def ffmpeg_dir() -> Path:
    """app\\ffmpeg (the smaller 'essentials' build) if present, else the installed ffmpeg."""
    from downloader import find_tool
    ff = find_tool("ffmpeg")
    if not ff:
        raise SystemExit("ffmpeg not found - install it with: winget install Gyan.FFmpeg")
    return Path(ff).parent


def main():
    BUILD.mkdir(exist_ok=True)
    icon = BUILD / "icon.ico"
    make_icon(icon)
    shutil.rmtree(DIST / "VideoCapture", ignore_errors=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed",
                    "--name", "VideoCapture", "--icon", str(icon),
                    "--distpath", str(DIST), "--workpath", str(BUILD / "work"), "--specpath", str(BUILD),
                    "--paths", str(APP), "--exclude-module", "tkinter", "--exclude-module", "unittest",
                    "--exclude-module", "pydoc", *[x for m in NOT_OURS for x in ("--exclude-module", m)],
                    str(APP / "main.py")], check=True)
    shutil.rmtree(TARGET, ignore_errors=True)
    (DIST / "VideoCapture").rename(TARGET)
    # software-OpenGL fallback (20 MB): the player's GPU picture modes need the real driver anyway
    (TARGET / "_internal" / "PySide6" / "opengl32sw.dll").unlink(missing_ok=True)

    ff = ffmpeg_dir()
    (TARGET / "ffmpeg").mkdir()
    for name in ("ffmpeg.exe", "ffprobe.exe"):
        shutil.copy2(ff / name, TARGET / "ffmpeg" / name)
    for lic in (ff / "LICENSE.txt", ff.parent / "LICENSE"):
        if lic.exists():
            shutil.copy2(lic, TARGET / "ffmpeg" / "LICENSE.txt")
            break
    print("bundled ffmpeg:", ff / "ffmpeg.exe")
    shutil.copytree(ROOT / "extension", TARGET / "extension")
    shutil.copytree(APP / "models", TARGET / "models")  # Silero speech detector for the subtitle sync
    shutil.copytree(APP / "shaders", TARGET / "shaders")  # Anime4K (player live upscaling + fast 4K files)
    if (APP / "tools" / "realesrgan").is_dir():           # Real-ESRGAN (best 4K files); git-ignored, 10 MB
        shutil.copytree(APP / "tools", TARGET / "tools")
    (TARGET / "HOW TO INSTALL.txt").write_text(
        "Video Capture\r\n=============\r\n\r\n"
        "1. Put this folder anywhere (for example C:\\Programs\\Video Capture) and start VideoCapture.exe.\r\n"
        "   (Windows may warn about an unknown app the first time: More info -> Run anyway.)\r\n\r\n"
        "2. Install the browser extension once:\r\n"
        "   - Chrome: open chrome://extensions    Edge: open edge://extensions\r\n"
        "   - turn on 'Developer mode'\r\n"
        "   - click 'Load unpacked' and choose the 'extension' folder inside this folder\r\n"
        "   - pin the extension icon\r\n\r\n"
        "3. Play a video in the browser - a download window pops up.\r\n\r\n"
        "Your list and settings are kept in %LOCALAPPDATA%\\VideoCapture (not in this folder),\r\n"
        "so this folder can be replaced by a newer version at any time.\r\n", encoding="utf-8")
    size = sum(f.stat().st_size for f in TARGET.rglob("*") if f.is_file())
    print(f"\nbuilt: {TARGET}\\VideoCapture.exe   ({size / 1048576:.0f} MB in total)")


if __name__ == "__main__":
    main()
