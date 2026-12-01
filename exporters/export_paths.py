"""Windows 文件操作与界面显示使用的路径。"""
import os


_WINDOWS_EXTENDED = '\\\\?\\'
_WINDOWS_EXTENDED_UNC = _WINDOWS_EXTENDED + 'UNC\\'


def filesystem_path(path):
    """让 Windows 文件操作可以打开超过传统 260 字符限制的路径。"""
    path = os.path.abspath(path)
    if os.name != 'nt' or path.startswith(_WINDOWS_EXTENDED):
        return path
    if path.startswith('\\\\'):
        return _WINDOWS_EXTENDED_UNC + path[2:]
    return _WINDOWS_EXTENDED + path


def display_path(path):
    """用于界面和返回值的普通磁盘路径。"""
    path = os.fspath(path)
    if path.startswith(_WINDOWS_EXTENDED_UNC):
        return '\\\\' + path[len(_WINDOWS_EXTENDED_UNC):]
    return path.removeprefix(_WINDOWS_EXTENDED)
