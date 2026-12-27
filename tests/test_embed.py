"""v2 阶段 4：本机 embedding。"""
import numpy as np
import pytest

from mailpilot import embed


def test_corrupted_download_is_rejected(tmp_path, monkeypatch):
    class Reply:
        def __enter__(self): return self
        def __exit__(self, *_): pass
        def raise_for_status(self): pass
        def iter_content(self, _): return [b"tampered"]

    monkeypatch.setattr(embed.requests, "get", lambda *_, **__: Reply())
    with pytest.raises(RuntimeError, match="sha256"):
        embed.download(tmp_path)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not (embed.MODEL_DIR / "model.onnx").exists(), reason="模型还没下载")
def test_same_meaning_across_languages_is_closer():
    e = embed.Embedder(threads=2)
    a, b, c = map(e.query, ("Your electricity bill is due", "您的电费账单到期了", "Football match tonight"))
    assert a.shape == (384,) and np.linalg.norm(a) == pytest.approx(1, abs=1e-5)
    assert a @ b > a @ c
    assert e.query("word " * 5000).shape == (384,)  # 超过 512 tokens 会截掉，不会出错
