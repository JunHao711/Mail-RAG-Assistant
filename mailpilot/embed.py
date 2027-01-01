"""本机 embedding：multilingual-e5-small。只有下载模型时连网，邮件不会送出去。"""
import hashlib
from pathlib import Path

import numpy as np
import onnxruntime
import requests
from tokenizers import Tokenizer

from mailpilot import config

REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
MODEL_ID = f"intfloat/multilingual-e5-small@{REVISION[:8]}"  # 存进数据库，换模型时用来分辨
URL = f"https://huggingface.co/intfloat/multilingual-e5-small/resolve/{REVISION}/onnx/"
MODEL_DIR = config.ROOT / "models" / f"multilingual-e5-small-{REVISION[:8]}"
FILES = {  # 固定版本并核对 sha256，笔电和 server 一定用同一个档
    "model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
}
MAX_TOKENS = 512


def _sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def download(folder: Path = MODEL_DIR, url: str = URL, files: dict[str, str] = FILES) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, expected in files.items():
        path = folder / Path(name).name
        if path.exists():
            continue
        tmp = path.with_suffix(".part")
        print(f"第一次使用，正在下载 {folder.name} 的 {path.name}（只需一次，全部模型最多约 600 MB）…", flush=True)
        try:
            with requests.get(url + name, stream=True, timeout=60) as r, tmp.open("wb") as f:
                r.raise_for_status()
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        except requests.RequestException as e:
            tmp.unlink(missing_ok=True)
            raise config.SetupError(f"模型下载失败（{type(e).__name__}）。请检查网络，再执行一次") from e
        if _sha256(tmp) != expected:
            tmp.unlink()
            raise config.SetupError(f"模型档案 {name} 的 sha256 不符，已删除")
        tmp.replace(path)


class Embedder:
    def __init__(self, threads: int = 0):  # 0 = 由 onnxruntime 决定
        download()
        self._tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.no_padding()
        self._counter = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))  # 切块用，不截断
        self._counter.no_truncation()
        self._counter.no_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads
        self._session = onnxruntime.InferenceSession(
            str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}

    def query(self, text: str) -> np.ndarray:
        """分类和搜索问题用 query: 前缀。"""
        return self._vector(f"query: {text}")

    def passage(self, text: str) -> np.ndarray:
        """被搜索的内容用 passage: 前缀。"""
        return self._vector(f"passage: {text}")

    def spans(self, text: str) -> list[tuple[int, int]]:
        """每个 token 在原文的位置。"""
        return self._counter.encode(text, add_special_tokens=False).offsets

    def _vector(self, text: str) -> np.ndarray:
        """逐段算，长度不同也不用 padding。"""
        ids = np.array([self._tokenizer.encode(text).ids], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": np.ones_like(ids),
                 "token_type_ids": np.zeros_like(ids)}
        out = self._session.run(None, {k: v for k, v in feeds.items() if k in self._inputs})[0]
        vector = out[0].mean(axis=0)
        return (vector / np.linalg.norm(vector)).astype(np.float32)
