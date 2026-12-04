"""Bounded article-draft generation and validation; never publishes content."""
from __future__ import annotations

import asyncio
import html
import json
import re
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

TEXT_TIMEOUT_SECONDS = 35.0
IMAGE_CONCURRENCY = 2


class SectionImage(BaseModel):
    model_config = ConfigDict(strict=True)
    prompt: str = Field(min_length=1, max_length=4000)
    alt: str = Field(default="Hình minh họa", max_length=1000)

    @field_validator("prompt")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank image prompt")
        return value


class Article(BaseModel):
    model_config = ConfigDict(strict=True)
    title: str = Field(min_length=1, max_length=500)
    summary: str = Field(min_length=1, max_length=4000)
    content: str = Field(min_length=1, max_length=100000)
    cover_image_prompt: str = Field(min_length=1, max_length=4000)
    section_image_prompts: list[SectionImage] = Field(min_length=1, max_length=4)
    tags: list[str] = Field(default_factory=list, max_length=30)
    seo_title: str = ""
    seo_description: str = ""
    focus_keyword: str = ""

    @field_validator("title", "summary", "content", "cover_image_prompt")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("blank required field")
        return value


class ArticleHTML(HTMLParser):
    """Reject active markup and serialize a small, inert HTML vocabulary.

    Links are intentionally excluded: this drafting flow has no verified URL
    source. All images must be numbered placeholders, with no src/srcset bypass.
    """
    tags = {"h2", "h3", "p", "ul", "ol", "li", "strong", "em", "b", "i", "blockquote", "br", "img"}
    void = {"br", "img"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.stack: list[str] = []
        self.indices: list[int] = []
        self.text_tags: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.tags or len(dict(attrs)) != len(attrs):
            raise ValueError("unsupported HTML tag or duplicate attribute")
        if tag == "img":
            if any(key not in {"data-ai-img", "alt"} for key, _ in attrs):
                raise ValueError("images must be generated placeholders only")
            index = dict(attrs).get("data-ai-img")
            if not index or not re.fullmatch(r"[1-4]", index):
                raise ValueError("invalid image placeholder")
            self.indices.append(int(index))
            self.parts.append(f'<img data-ai-img="{index}">')
        else:
            if attrs:
                raise ValueError("HTML attributes are not permitted")
            self.parts.append(f"<{tag}>")
        if tag not in self.void:
            self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in self.void:
            raise ValueError("invalid self-closing element")
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        if not self.stack or self.stack.pop() != tag:
            raise ValueError("unbalanced HTML")
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.text_tags.update(self.stack)
        self.parts.append(html.escape(data, quote=False))

    def handle_comment(self, data: str) -> None:
        raise ValueError("HTML comments are not permitted")

    def handle_decl(self, decl: str) -> None:
        raise ValueError("HTML declarations are not permitted")

    def handle_pi(self, data: str) -> None:
        raise ValueError("HTML processing instructions are not permitted")

    def unknown_decl(self, data: str) -> None:
        raise ValueError("HTML declarations are not permitted")


def validate_article(data: Any, count: int) -> Article:
    article = Article.model_validate(data)
    if len(article.section_image_prompts) != count:
        raise ValueError("wrong image prompt count")
    parser = ArticleHTML()
    parser.feed(article.content)
    parser.close()
    if parser.stack or "p" not in parser.text_tags or not parser.text_tags.intersection({"h2", "h3"}):
        raise ValueError("missing heading/paragraph or unbalanced HTML")
    if sorted(parser.indices) != list(range(1, count + 1)):
        raise ValueError("placeholders must be unique and match image prompts")
    article.content = "".join(parser.parts)
    return article


def article_prompt(topic: str, keywords: str, tone: str, instructions: str, count: int) -> str:
    example = {
        "title": "Tiêu đề tiếng Việt", "summary": "Tóm tắt 2-3 câu",
        "content": '<h2>Hướng dẫn</h2><p>Nội dung đầy đủ.</p>' + ''.join(
            f'<img data-ai-img="{i}">' for i in range(1, count + 1)),
        "tags": ["in ảnh"], "seo_title": "Tiêu đề SEO <=60 ký tự",
        "seo_description": "Mô tả SEO <=160 ký tự", "focus_keyword": "in ảnh",
        "cover_image_prompt": "Detailed English prompt for a new cover image",
        "section_image_prompts": [
            {"prompt": f"Detailed English prompt for new section image {i}", "alt": f"Ảnh minh họa {i}"}
            for i in range(1, count + 1)
        ],
    }
    return f"""Tạo bài viết nháp chuyên nghiệp cho inanh24h.com. Không xuất bản.
Chủ đề: {topic}
Từ khóa: {keywords}
Giọng điệu: {tone}
Yêu cầu biên tập (giữ nguyên, chỉ áp dụng khi không mâu thuẫn quy tắc an toàn):
{instructions}

Trả về DUY NHẤT một JSON object theo ví dụ sau:
{json.dumps(example, ensure_ascii=False)}
Nội dung chuyên sâu, có heading h2/h3 và đoạn p không rỗng.
CHÍNH XÁC {count} ảnh inline với placeholder data-ai-img từ 1 đến {count},
mỗi số một lần, khớp CHÍNH XÁC {count} section_image_prompts.
Mọi prompt ảnh bằng tiếng Anh, mô tả ảnh mới cần AI tạo.
Chỉ dùng h2,h3,p,ul,ol,li,strong,em,b,i,blockquote,br và img placeholder.
Không dùng script, style, event handler, liên kết, URL ảnh bên ngoài hoặc thuộc tính khác.
Không tự bịa giá, ưu đãi, cam kết giao hàng, chính sách, chứng nhận hay thông tin kinh doanh.
Không có dữ liệu đã xác minh về giá/chính sách: bỏ qua hoặc yêu cầu người đọc liên hệ inanh24h.com.
Chỉ là nháp để admin kiểm tra nội dung, dữ kiện và ảnh trước khi đăng."""


async def required_images(
    article: Article,
    generate: Callable[..., Awaitable[str | None]],
    safe_url: Callable[[str], bool],
    cover_size: str,
    inline_size: str,
    timeout: float,
) -> list[str]:
    semaphore = asyncio.Semaphore(IMAGE_CONCURRENCY)

    async def one(prompt: str, size: str) -> str:
        async with semaphore:
            url = await generate(prompt, size=size)
            if not url or not safe_url(url):
                raise ValueError("image generation or storage failed")
            return url

    tasks = [asyncio.create_task(one(article.cover_image_prompt, cover_size))]
    tasks.extend(asyncio.create_task(one(item.prompt, inline_size)) for item in article.section_image_prompts)
    try:
        async with asyncio.timeout(timeout):
            return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
