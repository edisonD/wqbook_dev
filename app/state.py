"""进程内状态（启动时设置）。"""
setup_code: str | None = None
started_at: str = ""
main_library_id: str = ""
main_library_name: str = ""
allow_restart: bool = True    # 恢复备份后自动重启（测试时关掉）
