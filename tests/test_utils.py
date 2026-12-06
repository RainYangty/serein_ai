from __future__ import annotations

from serein_ai.utils import clean_text, strip_mentions


def test_clean_text_strips_qq_face_markup():
    face = '<faceType=6,faceId="0",ext="eyJ0ZXh0IjoiIn0=">'
    assert clean_text(face) == ""
    assert clean_text(f"你好{face}呀") == "你好呀"
    assert clean_text("<mface=1>") == ""
    assert strip_mentions(f"<@123> {face} 在吗") == "在吗"
