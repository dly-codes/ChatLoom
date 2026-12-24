# 独立目录保留Python扩展和DLL，避免每次启动解包整套运行环境。
from pathlib import Path
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
datas = [(str(root/'LICENSE'), '.'), (str(root/'THIRD_PARTY_NOTICES.md'), '.')]
binaries = []
# venv可能基于Conda创建；仅从当前解释器及系统目录解析DLL，避免串入其他环境。
native = Path(sys.base_prefix)/'Library/bin'
runtime_names = ('libexpat.dll','expat.dll','libcrypto-3-x64.dll','libssl-3-x64.dll',
                 'libffi-8.dll','ffi-8.dll','sqlite3.dll','zlib.dll','bz2.dll','liblzma.dll')
if native.is_dir():
    os.environ['PATH'] = os.pathsep.join(str(path) for path in (
        native, Path(sys.base_prefix)/'DLLs', Path(sys.base_prefix),
        Path(os.environ['SystemRoot'])/'System32', Path(os.environ['SystemRoot'])))
    binaries += [(str(native/name), '.') for name in runtime_names if (native/name).is_file()]
hiddenimports = collect_submodules('chatloom') + ['win32crypt', 'win32api', 'win32file', 'win32process', 'win32security']
for package in ('pydantic_ai', 'pydantic_graph', 'genai_prices', 'imageio_ffmpeg'):
    package_datas, package_binaries, package_imports = collect_all(package)
    datas += package_datas; binaries += package_binaries; hiddenimports += package_imports
datas += [(str(root/'backend/src/chatloom/ai/skills'), 'chatloom/ai/skills')]
datas += copy_metadata('pydantic-ai-slim', recursive=True)
a = Analysis([str(root/'scripts/backend_entry.py')], pathex=[str(root/'backend/src')],
             binaries=binaries, datas=datas, hiddenimports=hiddenimports,
             excludes=['pytest', 'IPython', 'tkinter'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='chatloom-backend',
          debug=False, bootloader_ignore_signals=False, strip=False, upx=False, console=True)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='chatloom-backend')
