"""本机中译英：opus-mt-zh-en。信几乎都是英文，中文问题要先译成英文才比得到字。只有下载模型时连网。"""
import json
from functools import cache

import numpy as np
import onnxruntime
from tokenizers import Tokenizer

from mailpilot import config, embed

REVISION = "39d480d52a9ea3065a1f117adfe4dbc55de10e6f"
MODEL_DIR = config.ROOT / "models" / f"opus-mt-zh-en-{REVISION[:8]}"
URL = f"https://huggingface.co/Xenova/opus-mt-zh-en/resolve/{REVISION}/"
FILES = {
    "onnx/encoder_model_quantized.onnx": "84d5e171b626bc8b6b220d022ac58696e9528c25deeacca62b5cbf4364547a99",
    "onnx/decoder_model_quantized.onnx": "debcc3054b9ff9aaed972bd6e251a459abe1e2f1402da1efa63163dc2f46ef73",
    "tokenizer.json": "b306d0301cf280bfd647d7067b5ade2a97b987e6d678df110703c002433643ff",
}
END, PAD = 0, 65000  # 模型 config.json 的 eos；pad 也是开头的 token
MAX_TOKENS = 80
THREADS = 2


@cache
def _model():
    embed.download(MODEL_DIR, URL, FILES)
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = THREADS
    encoder, decoder = (onnxruntime.InferenceSession(
        str(MODEL_DIR / f"{n}_model_quantized.onnx"), options, providers=["CPUExecutionProvider"])
        for n in ("encoder", "decoder"))
    settings = json.loads((MODEL_DIR / "tokenizer.json").read_text(encoding="utf-8"))
    settings["normalizer"] = {"type": "NFKC"}  # 原档的 normalizer 是空的，tokenizers 载入会出错
    tokenizer = Tokenizer.from_str(json.dumps(settings))
    tokenizer.enable_truncation(256)
    return encoder, decoder, tokenizer


def to_english(text: str) -> str:
    # ponytail: 每步都重算整句，问题很短所以够快；要翻长文再改用 decoder_with_past
    encoder, decoder, tokenizer = _model()
    ids = np.array([tokenizer.encode(text).ids], dtype=np.int64)
    mask = np.ones_like(ids)
    hidden = encoder.run(None, {"input_ids": ids, "attention_mask": mask})[0]
    out = [PAD]
    while len(out) < MAX_TOKENS:
        scores = decoder.run(["logits"], {"input_ids": np.array([out], dtype=np.int64),
                                          "encoder_hidden_states": hidden, "encoder_attention_mask": mask})[0][0, -1]
        scores[PAD] = -np.inf
        token = int(scores.argmax())
        if token == END:
            break
        out.append(token)
    return tokenizer.decode(out[1:]).replace("▁", " ").strip()
