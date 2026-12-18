"""在版本适配边界统一消息类型，未知类型保留编号而不猜测含义。"""
TYPE_LABELS={1:'文本',3:'图片',34:'语音',43:'视频',47:'动画表情',48:'位置',49:'文件/链接/卡片',50:'音视频通话',10000:'系统消息',11000:'动画表情',8594229559345:'红包'}

def message_kind(value):
    if value is None or value=='':return '未知消息'
    if isinstance(value,int) or (isinstance(value,str) and value.strip().isdigit()):
        code=int(value)
        return TYPE_LABELS.get(code,f'未知消息（类型{code}）')
    if isinstance(value,str):return value.strip() or '未知消息'
    return '未知消息'

def normalize_content(raw_content,raw_kind):
    from .message_content import parse_message_content
    kind=message_kind(raw_kind)
    content=parse_message_content(raw_content,kind)
    # 保留来源编号，便于未来增加解码器；不因未知类型丢掉可读取正文。
    content['source_type']=raw_kind
    if not content.get('summary'):
        content['summary']=f'[{kind}]'
        content['text']=content.get('text') or content['summary']
    return kind,content
