"""将实际环境的许可文本收集到发布暂存目录，不导出本机安装路径。"""
import importlib.metadata as metadata
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT/'build/windows/licenses'


def main():
    # 仅清理本项目构建目录里的许可暂存文件。
    TARGET.resolve().relative_to((ROOT/'build').resolve())
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md'):
        shutil.copy2(ROOT/name, TARGET/name)
    shutil.copytree(ROOT/'third_party', TARGET/'third_party')
    packages = []
    for dist in metadata.distributions():
        name = dist.metadata.get('Name', '')
        if name.lower() == 'chatloom':
            continue
        slug = re.sub(r'[^A-Za-z0-9_.-]', '_', name)
        copied = []
        for index, file in enumerate(dist.files or []):
            if not any(part.lower().startswith(('license', 'notice', 'copying')) for part in file.parts):
                continue
            source = Path(dist.locate_file(file))
            if not source.is_file():
                continue
            folder = TARGET/'python'/slug
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder/f'{index}-{source.name}'
            shutil.copy2(source, destination)
            copied.append(destination.relative_to(TARGET).as_posix())
        packages.append({'name': name, 'version': dist.version, 'license': dist.metadata.get('License-Expression') or dist.metadata.get('License'), 'files': copied})
    (TARGET/'python-dependencies.json').write_text(json.dumps(packages, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    # Python本体和基于Conda解释器的标准库DLL许可不在pip元数据中。
    base = Path(sys.base_prefix)
    runtime = []
    folder = TARGET/'python-runtime'; folder.mkdir()
    for source in base.glob('LICENSE*'):
        if source.is_file():
            shutil.copy2(source, folder/source.name)
    names = {'libexpat.dll','expat.dll','libcrypto-3-x64.dll','libssl-3-x64.dll',
             'libffi-8.dll','ffi-8.dll','sqlite3.dll','zlib.dll','bz2.dll','liblzma.dll'}
    for file in (base/'conda-meta').glob('*.json'):
        data = json.loads(file.read_text(encoding='utf-8'))
        if data.get('name') != 'python' and not any(Path(name).name.lower() in names for name in data.get('files', [])):
            continue
        name = re.sub(r'[^A-Za-z0-9_.-]', '_', data['name'])
        source = Path(data.get('link', {}).get('source', base/'nonexistent'))/'info/licenses'
        if source.is_dir():
            shutil.copytree(source, folder/name)
        runtime.append({key: data.get(key) for key in ('name','version','license')})
    (folder/'components.json').write_text(json.dumps(runtime, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    import imageio_ffmpeg
    executable = imageio_ffmpeg.get_ffmpeg_exe()
    for option, filename in [('-L','ffmpeg-license-summary.txt'),('-version','ffmpeg-build.txt')]:
        result = subprocess.run([executable, '-hide_banner', option], capture_output=True, check=True)
        (TARGET/filename).write_bytes(result.stdout+result.stderr)
    print(f'发布许可已收集：{len(packages)}个Python发行包及FFmpeg信息')


if __name__ == '__main__':
    main()
