"""抽出 PDF 的文字。在另一个进程跑：坏掉的 PDF 卡住或当掉，都不会影响同步。"""
import io
import json
import logging
import subprocess
import sys

from mailpilot import config

MAX_BYTES, MAX_PAGES = 10 * 1024 * 1024, 20
TIMEOUT = 60
MIN_CHARS = 20  # 整份少于这么多字，当作扫描图片


def _read(data: bytes) -> tuple[str, str | None]:
    from pypdf import PdfReader  # 只在子进程载入

    logging.disable()  # pypdf 的警告可能含有文件内容
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):  # 空密码 = 不用密码就能打开
        return "", "password"
    if len(reader.pages) > MAX_PAGES:
        return "", "too_many_pages"
    text = "\n\n".join(page.extract_text() for page in reader.pages)
    text = text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8").strip()
    return (text, None) if len(text) >= MIN_CHARS else ("", "no_text")


def extract(data: bytes) -> tuple[str, str | None]:
    """(文字, 跳过原因)。读到文字时原因是 None。"""
    if len(data) > MAX_BYTES:
        return "", "too_big"
    try:
        r = subprocess.run([sys.executable, "-m", "mailpilot.pdf"], input=data, capture_output=True,
                           timeout=TIMEOUT, cwd=config.ROOT)
        text, reason = json.loads(r.stdout)
        return text, reason
    except subprocess.TimeoutExpired:
        return "", "timeout"
    except ValueError:  # 子进程出错；stderr 可能含有内容，所以不记录
        return "", "broken"


if __name__ == "__main__":
    print(json.dumps(_read(sys.stdin.buffer.read())))
