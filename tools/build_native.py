"""Build the optional C++17 search library with the system compiler."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from engine.native import source_id

SUFFIX = {"win32": ".dll", "darwin": ".dylib"}.get(sys.platform, ".so")
LIBRARY = "_surakarta_native" + SUFFIX


def _msvc_environment() -> dict[str, str]:
    """Load the x64 developer environment even in a regular PowerShell window."""
    if os.environ.get("VSCMD_ARG_TGT_ARCH") == "x64" and "VCToolsInstallDir" in os.environ:
        return os.environ.copy()
    programs = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    vswhere = programs / "Microsoft Visual Studio/Installer/vswhere.exe"
    missing = "Install Visual Studio C++ build tools with the x64 toolset and Windows SDK."
    if not vswhere.is_file():
        raise RuntimeError(missing)
    install = subprocess.check_output(
        [vswhere, "-latest", "-products", "*", "-requires",
         "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath", "-utf8"],
        encoding="utf-8-sig",
    ).strip()
    if not install:
        raise RuntimeError(missing)
    # Only the fixed setup command runs via cmd. Keep paths out of its command
    # string and read the Unicode environment, including non-ASCII paths.
    output = subprocess.check_output(
        [os.environ["COMSPEC"], "/d", "/u", "/c", r".\vcvars64.bat >nul && set"],
        cwd=Path(install) / "VC/Auxiliary/Build", encoding="utf-16-le",
    )
    env = {}
    for line in output.splitlines():
        name, _, value = line.partition("=")
        if name:
            env[name.upper()] = value
    if "VCTOOLSINSTALLDIR" not in env:
        raise RuntimeError(missing)
    return env


def _compile(source: Path, work: Path) -> None:
    fingerprint = "SA_SOURCE_ID=" + source_id(source.parent).decode("ascii")
    mingw = os.environ.get("SURAKARTA_MINGW_CXX")
    if sys.platform == "win32" and mingw:
        compiler = Path(mingw).resolve(strict=True)
        env = os.environ.copy()
        env["PATH"] = str(compiler.parent) + os.pathsep + env.get("PATH", "")
        command = [compiler, "-std=c++17", "-O3", "-DNDEBUG", "-D" + fingerprint,
                   "-static", "-shared", source, "-o", LIBRARY]
    elif sys.platform == "win32":
        env = _msvc_environment()
        compiler = Path(env["VCTOOLSINSTALLDIR"]) / "bin/Hostx64/x64/cl.exe"
        command = [compiler, "/nologo", "/std:c++17", "/utf-8", "/EHsc", "/O2",
                   "/DNDEBUG", "/D" + fingerprint, "/LD", "/MT", source, "/link", "/OUT:" + LIBRARY]
    else:
        env = os.environ.copy()
        link = "-dynamiclib" if sys.platform == "darwin" else "-shared"
        command = [env.get("CXX", "c++"), "-std=c++17", "-O3", "-DNDEBUG", "-fPIC",
                   "-D" + fingerprint, link, source, "-o", LIBRARY]
    env.update(TEMP=str(work), TMP=str(work), TMPDIR=str(work))
    subprocess.run(command, cwd=work, env=env, check=True)


def build(root: Path = ROOT) -> Path:
    root = root.resolve()
    source = root / "native" / "engine.cpp"
    destination = root / "engine" / LIBRARY
    staging = root / "build"
    staging.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="native-", dir=staging) as folder:
        work = Path(folder)
        _compile(source, work)
        # A failed build or locked destination leaves the previous engine intact.
        (work / LIBRARY).replace(destination)
    return destination


if __name__ == "__main__":
    try:
        print(f"Built {build()}")
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(f"Native build failed: {error}")
