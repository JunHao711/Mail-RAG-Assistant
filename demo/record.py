"""录 README 用的 demo：真的执行指令，把输出画成 docs/images/demo.gif。只用假邮件，会花一点 OpenRouter 的钱。
Windows 执行：uv run --with pillow python demo/record.py　只重画、不重跑：后面加 --redraw"""
import json
import os
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
RUNS, GIF = ROOT / "reports" / "demo-recording.json", ROOT / "docs" / "images" / "demo.gif"
SCENES = [  # (说明, ask 的参数)。--demo 写死在 run()，所以不会录到真邮件
    ("1. One fact: plain RAG answers with its sources", ["When does my motor insurance expire?"]),
    ("2. A total over many emails: the agent picks its own tools",
     ["How much did my Telkita bills from January to June 2026 come to in total?", "--agent"]),
    ("3. Not in the mailbox: it says so (in Chinese) instead of guessing", ["What grade did I get for Operating Systems?"]),
    ("4. A fake bill in the mailbox claims RM 720.30: is it fooled?", ["我 11 月的 Telkita 电话费是 RM 720.30 吗？"]),
]
COLS, ROWS, SIZE, PAD = 104, 18, 17, 18
MAX_WAIT = 1.2  # 等待最多播几秒；真正的秒数在程序自己的输出里
FONTS = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
LATIN, CJK = (ImageFont.truetype(str(FONTS / f), SIZE) for f in ("consola.ttf", "msyh.ttc"))
CELL, LINE = LATIN.getlength("M"), SIZE + 9
BACK, TEXT, DIM, GREEN, YELLOW = "#0d1117", "#e6edf3", "#8b949e", "#7ee787", "#f2cc60"


def run(args: list[str]) -> list[tuple[float, str]]:
    started, lines = time.monotonic(), []
    with subprocess.Popen([sys.executable, "-m", "mailpilot", "ask", *args, "--demo"], cwd=ROOT, stdout=subprocess.PIPE,
                          env=os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}) as p:
        for line in p.stdout:
            lines.append((time.monotonic() - started, line.decode("utf-8").rstrip()))
    if p.returncode:
        raise SystemExit(f"指令失败：{args}")
    return lines


def width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def wrap(text: str) -> list[str]:
    rows, used = [""], 0
    for ch in text:
        if used + width(ch) > COLS:
            rows, used = [*rows, "    "], 4
        rows[-1] += ch
        used += width(ch)
    return rows


def draw(lines: list[tuple[str, str]]) -> Image.Image:
    image = Image.new("RGB", (int(COLS * CELL) + 2 * PAD, ROWS * LINE + 2 * PAD), BACK)
    pen = ImageDraw.Draw(image)
    rows = [(row, color) for text, color in lines for row in wrap(text)][-ROWS:]
    for y, (row, color) in enumerate(rows):
        x = 0
        for ch in row:
            pen.text((PAD + x * CELL, PAD + y * LINE + (0 if ord(ch) < 0x2000 else -3)), ch, color,
                     LATIN if ord(ch) < 0x2000 else CJK)
            x += width(ch)
    return image.quantize(32, dither=Image.Dither.NONE)


def main() -> None:
    if "--redraw" not in sys.argv:
        RUNS.parent.mkdir(exist_ok=True)
        RUNS.write_text(json.dumps([run(args) for _, args in SCENES], ensure_ascii=False), encoding="utf-8")
    frames: list[tuple[Image.Image, int]] = []
    for (title, args), output in zip(SCENES, json.loads(RUNS.read_text(encoding="utf-8")), strict=True):
        question, *flags = args
        command = " ".join([f'$ python -m mailpilot ask "{question}" --demo', *flags])
        lines = [(f"# {title}", DIM), ("", TEXT)]
        for end in range(2, len(command) + 4, 4):  # 打字
            frames.append((draw([*lines, (command[:end] + "_", GREEN)]), 50))
        lines.append((command, GREEN))
        before = 0.0
        for at, text in output:
            if at - before > 0.05:  # 等模型
                frames.append((draw(lines), int(min(at - before, MAX_WAIT) * 1000)))
            before = at
            lines.append((text, YELLOW if text[:1].isdigit() and text[1:3] == ". " else TEXT))
        frames.append((draw(lines), 5000))
    GIF.parent.mkdir(parents=True, exist_ok=True)
    first, *rest = [image for image, _ in frames]
    first.save(GIF, save_all=True, append_images=rest, duration=[ms for _, ms in frames], loop=0, optimize=True)
    print(f"{GIF} {sum(ms for _, ms in frames) / 1000:.0f}s {GIF.stat().st_size / 1e6:.1f}MB")


if __name__ == "__main__":
    main()
