"""独立程序离线自检：仅使用人工演示数据和模拟模型，不查询个人微信。"""
import asyncio
import io
import json
import subprocess
import tempfile
import ctypes
import os
import ssl


def run():
    from PIL import Image
    import imageio_ffmpeg
    import win32api
    import win32crypt
    import zstandard
    import certifi
    from chatloom.resources import resource_root
    from chatloom.ai.tools import SKILLS, skill_text
    from chatloom.ai.repository import Repository
    from chatloom.ai.service import AIService
    from chatloom.adapters.demo_reader import DemoReader
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.function import FunctionModel, DeltaToolCall
    assert (resource_root()/'LICENSE').is_file()
    assert (resource_root()/'THIRD_PARTY_NOTICES.md').is_file()
    assert all(skill_text(name) for name in SKILLS)
    assert ctypes.windll.kernel32.GetCurrentProcessId() == os.getpid()
    ssl.create_default_context(cafile=certifi.where())
    value = b'chatloom-build-check'
    assert win32crypt.CryptUnprotectData(win32crypt.CryptProtectData(value, 'build-check', None, None, None, 0), None, None, None, 0)[1] == value
    assert zstandard.ZstdDecompressor().decompress(zstandard.ZstdCompressor().compress(value)) == value
    output = io.BytesIO(); Image.new('RGB', (1, 1)).save(output, format='JPEG'); assert output.getvalue()
    result = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-version'], capture_output=True, check=True)
    assert b'ffmpeg version' in result.stdout

    async def exercise(directory):
        reader = DemoReader(); repo = Repository(directory)
        async def stream(messages, info):
            returned = {part.tool_name: part.content for message in messages for part in message.parts if isinstance(part, ToolReturnPart)}
            for name, args in [('get_analysis_scope', {}), ('select_time_range', {'source':'reference'}), ('get_conversation_batch', {})]:
                if name not in returned:
                    yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
                    return
            yield '离线构建验证通过。[W:'+returned['get_conversation_batch']['rows'][0][0]+']'
        service = AIService(lambda event: None, repo, FunctionModel(stream_function=stream), lambda account: reader)
        try:
            accepted = await service.dispatch('ask', {'question':'核实人工演示材料','scope':{'account':reader.account,'session_usernames':[reader.chats[0]['username']]}})
            await service.active
            report = repo.conversation(accepted['conversation_id'], reader.account)['runs'][0]
            assert report['status'] == 'completed' and report['citations'], report.get('error')
        finally:
            await service.close()
    with tempfile.TemporaryDirectory(prefix='chatloom-build-check-') as directory:
        asyncio.run(exercise(directory))
    print(json.dumps({'ok':True,'checks':['skills','licenses','windows_native','image','ffmpeg','offline_agent']}, ensure_ascii=False))
