"""应用读取入口；版本、密钥、原始SQL与媒体均由适配器负责。"""
from chatloom.adapters.wechat.gateway import WeChatDB,list_accounts,detect_running_accounts,MediaDownloader,parse_message_content,configure
