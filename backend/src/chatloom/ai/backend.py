# 来源：本地已验证项目 wechat_ai/backend.py；ChatLoom迁移修改：模块边界与端口通信，保留功能契约。
"""独立 AI 子进程，JSON 行协议支持请求响应与流式事件。"""

import asyncio
import contextlib
import json
import sys
import threading
import os
from pathlib import Path
from decimal import Decimal

from .service import AIService


def encode_message(payload):
    """费用采用十进制字符串传输，Token 等整数字段保持数值类型。"""
    def encode_extra(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError(f"不支持的通信数据类型：{type(value).__name__}")

    return json.dumps(payload, ensure_ascii=False, default=encode_extra) + "\n"


async def main():
    """持续接收指令，模型运行期间仍可处理取消和历史查询。"""
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    output = sys.stdout
    lock = threading.Lock()

    def send(payload):
        with lock:
            output.write(encode_message(payload))
            output.flush()

    with contextlib.redirect_stdout(sys.stderr):
        from chatloom.application.chat_reader import configure
        data=Path(os.environ.get("CHATLOOM_DATA_DIR") or Path(os.environ.get("LOCALAPPDATA",Path.home()))/"ChatLoom")
        configure(data)
        service = AIService(send)
        service.tasks.start()
        balance_tasks = set()

        async def respond_balance(request):
            """余额网络请求独立等待，不阻塞读取停止任务等指令。"""
            try:
                result = await service.dispatch("balance", request.get("params", {}))
                send({"id": request["id"], "result": result})
            except Exception as exc:
                send({"id": request.get("id"), "error": str(exc)})
        try:
            while True:
                line = await asyncio.to_thread(sys.stdin.readline)
                if not line:
                    break
                request = {}
                try:
                    request = json.loads(line)
                    if request["method"] == "balance":
                        task = asyncio.create_task(respond_balance(request))
                        balance_tasks.add(task)
                        task.add_done_callback(balance_tasks.discard)
                        continue
                    result = await service.dispatch(request["method"], request.get("params", {}))
                    send({"id": request["id"], "result": result})
                except Exception as exc:
                    send({"id": request.get("id"), "error": str(exc)})
        finally:
            for task in balance_tasks:
                task.cancel()
            if balance_tasks:
                await asyncio.gather(*balance_tasks, return_exceptions=True)
            await service.close()


if __name__ == "__main__":
    asyncio.run(main())
