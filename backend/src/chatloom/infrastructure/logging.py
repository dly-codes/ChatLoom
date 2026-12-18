"""提供上游兼容日志入口，不接管标准输出或根日志配置。"""
import logging
wxlog=logging.getLogger('chatloom.wechat')
