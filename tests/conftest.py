"""测试共用设置：用一个临时数据目录，不碰 data/。要在导入 app 之前设好。"""
import os
import tempfile

os.environ.setdefault("WQ_DATA", tempfile.mkdtemp(prefix="wqbook-test-"))
