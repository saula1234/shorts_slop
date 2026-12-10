from types import SimpleNamespace
from unittest.mock import Mock

from PIL import ImageFont

from chess_slop import multiverse_video as video


def test_caption_highlight_keeps_word_positions_and_baselines(monkeypatch):
    monkeypatch.setattr(video, "font", lambda _name, size: ImageFont.load_default(size=size))
    text = "ENDGAME is invading all four at once. When a king falls, its world breaks apart."
    words = [{"text": token.rstrip(".,"), "t0": i / 3} for i, token in enumerate(text.split())]
    words = video._caption_words(text, words)
    pages = video._caption_pages(words)
    assert words[6]["text"] == "once."
    assert [i for page in pages for row in page for i in row] == list(range(len(words)))

    renderer = video.Renderer.__new__(video.Renderer)
    renderer.lines = [SimpleNamespace(words=words)]
    renderer.caption_pages = [pages]
    for size, limit in video.CAPTION_SIZES:
        f = video.font("segoeui.ttf", size)
        for page in pages:
            for row in page:
                assert sum(f.getlength(words[i]["text"] + " ") for i in row) <= limit

        draw = Mock()
        renderer._captions(draw, (0, 0, 0), 40, 100, size)
        first = draw.text.call_args_list
        draw.reset_mock()
        renderer._captions(draw, (0, 0, 1), 40, 100, size)
        second = draw.text.call_args_list
        assert [c.args for c in first] == [c.args for c in second]
        assert all(c.kwargs["anchor"] == "ls" for c in first + second)
        assert [c.kwargs["fill"] for c in first] != [c.kwargs["fill"] for c in second]
        assert {c.args[0][1] for c in first[:len(pages[0][0])]} == {100 + f.getmetrics()[0]}
