"""切题引擎。统一接口：输入一页图片，输出每道题的框（相对坐标）。"""
from .base import SplitError, SplitQuestion, get_engine, ENGINES  # noqa: F401
