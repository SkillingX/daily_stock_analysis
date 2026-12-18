"""专项存档正文单次读取（issue #124/#125 共用契约，#126 审查收敛）。

基本面/财务/板块三个专项服务的 ``read_report_body``/``ReportBodyMissing``
定义完全相同，收敛到这一处域内实现：文件缺失（含记录无 ``md_path``）或
正文零字节/纯空白 → ``ReportBodyMissing``（详情/下载/深研联动按 404 口径，
与版本已删除同语义）；权限、解码等实际读取故障原样抛出（``OSError`` /
``UnicodeDecodeError``），由调用方按读取失败呈现，不与「版本已删除」混同。
API 层 404/5xx 的解释差异由各端点既有异常处理保留。
"""
from pathlib import Path
from typing import Any, Dict

__all__ = ["ReportBodyMissing", "read_report_body"]


class ReportBodyMissing(Exception):
    """记录在而正文缺失/零字节/纯空白（404 口径，与版本已删除同语义）。"""


def read_report_body(record: Dict[str, Any]) -> str:
    """真实正文一次性读取：正文随资格检查的单次读取带回，不二次打开同一路径。"""
    try:
        path = Path(record["md_path"])
    except (KeyError, TypeError) as exc:
        raise ReportBodyMissing("记录缺少正文路径") from exc
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ReportBodyMissing(str(path)) from exc
    if not text.strip():
        raise ReportBodyMissing(str(path))
    return text
