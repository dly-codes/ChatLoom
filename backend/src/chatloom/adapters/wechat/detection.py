"""仅根据进程、文件版本及打开的数据库句柄识别客户端，不按目录时间猜在线账号。"""
import os,platform
from pathlib import Path
from chatloom.domain.identity import stable_id

SUPPORTED_BUILDS={'4.2.1.11'}

def discover():
    if platform.system()!='Windows':return []
    import psutil,win32api
    from .v4.vendor_db import list_accounts
    processes=[]
    for p in psutil.process_iter(['pid','name','exe']):
        if (p.info['name'] or '').lower()!='weixin.exe':continue
        try:
            info=win32api.GetFileVersionInfo(p.info['exe'],'\\');ms,ls=info['FileVersionMS'],info['FileVersionLS']
            version='.'.join(map(str,[ms>>16,ms&65535,ls>>16,ls&65535]))
            paths=[os.path.normcase(os.path.abspath(f.path)) for f in p.open_files()]
            processes.append((version,paths))
        except (psutil.Error,OSError):continue
    result=[]
    for native in list_accounts():
        root=os.path.normcase(os.path.abspath(native['path']))
        matched=[version for version,paths in processes if any(f.startswith(root+os.sep) for f in paths)]
        version=matched[0] if len(set(matched))==1 else (processes[0][0] if len({v for v,_ in processes})==1 else 'unknown')
        source_id=stable_id('wechat.windows',str(Path(native['path']).parent).casefold())
        account={'id':stable_id(source_id,native['account']),'native_id':native['account'],'display_name':native.get('self_nick') or native['account'],'source_id':source_id,'adapter_id':'wechat.windows.v4','version':version,'online':True if matched else None,'supported':version in SUPPORTED_BUILDS,'note':'版本适配为候选支持，连接后校验数据库结构；未确认在线时请手动选择账号'}
        result.append({'account':account,'descriptor':{'provider':'wechat','account':account,'data_root':str(Path(native['path']).parent)}})
    return result
