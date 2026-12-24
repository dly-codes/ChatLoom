"""冻结程序的资源定位不能依赖开发机源码路径。"""
import sys
from pathlib import Path
from chatloom.resources import resource_root


def test_source_resources_exist():
    assert resource_root() == Path(__file__).resolve().parents[1]
    assert (resource_root()/'LICENSE').is_file()


def test_frozen_resources_use_bundle(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    assert resource_root() == tmp_path
