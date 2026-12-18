"""隔离采集进程；标准输出仅传输JSON，任何上游输出转到标准错误。"""
import contextlib,json,sys
from chatloom.adapters.registry import adapter

def main():
    sys.stdout.reconfigure(encoding='utf-8');sys.stdin.reconfigure(encoding='utf-8')
    output=sys.stdout
    def send(item):output.write(json.dumps(item,ensure_ascii=False,default=str)+'\n');output.flush()
    with contextlib.redirect_stdout(sys.stderr):
        try:
            request=json.loads(sys.stdin.readline());source=adapter(request['provider'])
            if request['method']=='accounts':send({'type':'accounts','items':source.accounts()})
            else:
                for batch in source.batches(request['descriptor'],request.get('checkpoints',{}),request.get('history_days')):send({'type':'batch','batch':batch})
            send({'type':'done'})
        except Exception as exc:
            # 不将异常上下文、密钥或聊天正文回传到界面。
            send({'type':'error','error':type(exc).__name__,'message':'数据源读取失败，请检查账号登录、64位Python、客户端版本和数据权限。'})
            raise
if __name__=='__main__':main()
