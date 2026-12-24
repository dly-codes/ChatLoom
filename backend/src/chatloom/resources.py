"""源码与独立后端共用的只读资源定位，不将业务数据写入安装目录。"""
import sys
from pathlib import Path


def resource_root():
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[3]
