from __future__ import annotations

import pytest

from serein_ai.web import extract_urls, html_to_text, is_public_url


def test_extract_urls_trims_chinese_punctuation():
    text = (
        "看这个 https://example.com/a。 还有 http://example.org/b) 以及重复 https://example.com/a"
    )
    assert extract_urls(text) == ["https://example.com/a", "http://example.org/b"]


def test_html_to_text_strips_scripts_and_keeps_title():
    title, text = html_to_text(
        "<html><head><title>标题</title><style>x</style></head>"
        "<body><script>alert(1)</script><p>正文 <b>内容</b></p></body></html>"
    )
    assert title == "标题"
    assert "正文" in text
    assert "内容" in text
    assert "alert" not in text
    assert "x" not in text


@pytest.mark.asyncio
async def test_private_urls_are_rejected():
    assert await is_public_url("http://127.0.0.1/") is False
    assert await is_public_url("http://10.0.0.1/") is False
    assert await is_public_url("file:///etc/passwd") is False
