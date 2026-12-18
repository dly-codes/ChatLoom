# 源自本地验证项目的消息解析模块；ChatLoom迁入，见第三方来源记录。
"""将微信消息 XML 转为可读内容，供桌面界面和 AI 工具共同使用。"""

import re
import html
import xml.etree.ElementTree as ET

MEDIA_TYPES = {"3": "图片", "34": "语音", "43": "视频", "47": "动画表情"}


def parse_message_content(content, kind="", _depth=0):
    """保留普通文本，提取引用、文件和链接卡片；不执行或加载 XML 内容。"""
    text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else str(content or "")
    plain = {"kind": "text", "text": text, "summary": text}
    if kind in MEDIA_TYPES:
        label = f"[{MEDIA_TYPES[kind]}]"
        return {"kind": "text", "text": label, "summary": label}
    if kind in ("文本", "text", "1"):
        return plain
    source = re.sub(r"^[^<\r\n]{1,200}:\s*(?=<\?xml|<msg\b)", "", text.strip())
    looks_xml = source.startswith(("<?xml", "<msg", "<appmsg"))
    if not looks_xml:
        return plain
    fallback = {"kind": "card", "label": "消息卡片", "text": "暂无法解析此消息卡片", "summary": "[消息卡片] 暂无法解析"}
    if _depth >= 4 or len(source) > 2 * 1024 * 1024 or re.search(r"<!\s*(DOCTYPE|ENTITY)", source, re.I):
        return fallback
    try:
        root = ET.fromstring(source)
    except ET.ParseError:
        # 历史引用摘要可能已被截短；能恢复完整标题时仍提供可读预览。
        title_match = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", source, re.S)
        if title_match:
            title = html.unescape(title_match[1])[:2000]
            return {"kind": "card", "label": "消息卡片", "text": title,
                    "summary": f"[消息卡片] {title}（内容不完整）"}
        return fallback
    app = root if root.tag == "appmsg" else root.find("appmsg")
    if app is None:
        label = next((label for node, label in (("img", "图片"), ("videomsg", "视频"), ("voicemsg", "语音"), ("emoji", "动画表情")) if root.find(node) is not None), "消息卡片")
        return {"kind": "card", "label": label, "text": f"[{label}]", "summary": f"[{label}]"}

    def value(parent, name):
        node = parent.find(name)
        return (node.text or "").strip() if node is not None else ""

    title, description, app_type = value(app, "title"), value(app, "des"), value(app, "type")
    if app_type == "57":
        quote = app.find("refermsg")
        sender = value(quote, "displayname") or value(quote, "fromusr") or "原消息" if quote is not None else "原消息"
        quoted = parse_message_content(value(quote, "content"), value(quote, "type"), _depth + 1)["summary"] if quote is not None else "引用内容不可用"
        result = {"kind": "quote", "label": "引用回复", "text": title or "[引用回复]",
                  "quote": {"sender": sender, "text": quoted[:4000]}}
        result["summary"] = f"{result['text']}\n引用 {sender}：{quoted}"
        return result
    label = {"5": "链接", "6": "文件", "19": "聊天记录", "33": "小程序", "36": "小程序", "2000": "转账", "2001": "红包"}.get(app_type, "消息卡片")
    result = {"kind": "card", "label": label, "text": title or f"[{label}]", "description": description}
    if app_type == "6":
        size = value(app, "appattach/totallen")
        if size.isdigit() and len(size) <= 20:
            result["size_bytes"] = int(size)
    url = value(app, "url")
    if url.startswith(("https://", "http://")):
        result["url"] = url
    result["summary"] = "\n".join(part for part in (f"[{label}] {result['text']}", description, result.get("url")) if part)
    return result
