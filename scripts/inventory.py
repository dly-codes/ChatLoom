"""记录安装依赖版本与许可证元数据；发行时仍需包含各依赖的完整许可文本。"""
import importlib.metadata as metadata
import argparse,json,subprocess,sys
from pathlib import Path
root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser();parser.add_argument('--skip-lock',action='store_true');args=parser.parse_args()
python=[]
for dist in metadata.distributions():
    if dist.metadata.get('Name','').lower()=='chatloom':continue
    python.append({'name':dist.metadata.get('Name'),'version':dist.version,'license_expression':dist.metadata.get('License-Expression'),'license_summary':(dist.metadata.get('License') or '').split('\n')[0][:200],'license_files':[str(f).replace('\\','/') for f in dist.files or [] if 'license' in str(f).lower() or 'notice' in str(f).lower()]})
node=[]
for file in (root/'apps/desktop/node_modules').rglob('package.json'):
    try:
        data=json.loads(file.read_text(encoding='utf-8'))
        if data.get('name') and data.get('version'):node.append({'name':data['name'],'version':data['version'],'license':data.get('license'),'path':str(file.parent.relative_to(root)).replace('\\','/')})
    except (ValueError,OSError):pass
(root/'third_party/DEPENDENCIES.json').write_text(json.dumps({'note':'许可证元数据清单不是对各依赖许可文本的替代；构建发行包必须随包包含对应LICENSE/NOTICE及Electron/Chromium许可文件。','python':sorted(python,key=lambda d:d['name'].lower()),'node':sorted(node,key=lambda d:d['name'].lower())},ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')
if not args.skip_lock:
    locked=subprocess.check_output([sys.executable,'-m','pip','freeze','--exclude-editable'],text=True)
    (root/'requirements.lock.txt').write_text(locked,encoding='utf-8',newline='\n')
print('Dependency inventory written'+('' if args.skip_lock else '; Python lock written'))
