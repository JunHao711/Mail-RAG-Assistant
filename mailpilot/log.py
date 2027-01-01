"""本机 log：只记 ID、数量、耗时、错误类型，不记邮件内容、标题、寄件人。"""
import datetime as dt
import logging

from mailpilot import config

LOG_DIR = config.ROOT / "logs"
log = logging.getLogger("mailpilot")  # 只收本项目的讯息，不收第三方套件的
log.addHandler(logging.NullHandler())  # 还没 setup 时不要印到画面


def setup(keep_days: int) -> None:
    """每天一个档，并删掉超过 keep_days 的旧档。每次同步开始时呼叫。"""
    LOG_DIR.mkdir(exist_ok=True)
    today = dt.date.today()
    for path in LOG_DIR.glob("*.log"):
        try:
            if (today - dt.date.fromisoformat(path.stem)).days > keep_days:
                path.unlink()
        except ValueError:  # 不是我们产生的档名
            pass
    for old in log.handlers[:]:
        log.removeHandler(old)
        old.close()
    handler = logging.FileHandler(LOG_DIR / f"{today}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
