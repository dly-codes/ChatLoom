"""稳定身份生成，不依赖消息存储；保持已有账号与演示ID算法不变。"""
import json,uuid

def stable_id(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,json.dumps(parts,ensure_ascii=False)))
