from __future__ import annotations

import asyncio
import base64
import html
import json
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from motor.motor_asyncio import AsyncIOMotorDatabase
from openai import AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError

from app.api.v1.ai_article import TEXT_TIMEOUT_SECONDS, article_prompt, required_images, validate_article
from app.api.v1.auth import require_admin
from app.api.v1.content_admin import store_image_bytes
from app.core.config import settings
from app.db.mongo import get_db

router = APIRouter(prefix="/admin/ai", tags=["ai-assistant"])

# Vertex Key image model used for generated cover / inline images (from settings).
COVER_IMAGE_SIZE = "1536x1024"
INLINE_IMAGE_SIZE = "1200x800"


def _slugify(text: str) -> str:
    text = unicodedata.normalize("NFD", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    text = text.lower()
    text = text.replace("đ", "d").replace("ð", "d")
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")[:120]


def _make_client() -> AsyncOpenAI:
    if not settings.ai_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI service is not configured (missing ai_api_key).",
        )
    return AsyncOpenAI(base_url=settings.ai_base_url, api_key=settings.ai_api_key, timeout=90.0)


def _strip_code_fence(text: str) -> str:
    """Remove a leading/trailing ```json ... ``` fence if present."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned).strip()
    return cleaned


async def _generate_image_via_vertex(prompt: str, model: str | None = None, size: str = COVER_IMAGE_SIZE) -> str | None:
    """Generate an image via Vertex Key's OpenAI-compatible image endpoint.

    Returns the public URL of the stored image, or None on failure (fail-soft).
    """
    if not settings.ai_api_key:
        return None
    image_model = model or settings.ai_image_model
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(
                f"{settings.ai_base_url.rstrip('/')}/images/generations",
                headers={"Authorization": f"Bearer {settings.ai_api_key}", "Content-Type": "application/json"},
                json={"model": image_model, "prompt": prompt, "size": size, "n": 1},
            )
            response.raise_for_status()
            data = response.json()
        content = data["data"][0]["b64_json"]
        if "," in content:
            content = content.split(",", 1)[1]
        raw_bytes = base64.b64decode(content)
        url = await store_image_bytes(raw_bytes, "image/png", "content")
        return url
    except Exception:
        return None


SYSTEM_PROMPT = """Bạn là trợ lý AI chuyên nghiệp cho website inanh24h.com — dịch vụ in ảnh online tại Việt Nam.
Các sản phẩm chính: in ảnh canvas, lịch ảnh, photobook, ảnh passport, in ảnh khung, in ảnh pha lê.

QUAN TRỌNG — Quy tắc tạo nội dung:
1. Luôn tạo nội dung ĐẦY ĐỦ, CHUYÊN NGHIỆP ngay trong tool call / JSON — không tạo stub hay placeholder
2. Nội dung HTML phải có heading (<h2>, <h3>), đoạn văn (<p>), danh sách (<ul><li>)
3. Mọi prompt ảnh (cover_image_prompt, section_image_prompts[].prompt) phải bằng tiếng Anh, mô tả chi tiết
4. Không tự bịa giá, ưu đãi, chính sách, cam kết giao hàng hay thông tin kinh doanh; chỉ dùng dữ kiện đã xác minh
5. SEO title và description phải tối ưu cho từ khóa in ảnh
6. Mọi nội dung là DRAFT — admin xem xét trước khi đăng

Khi tạo bài viết có ảnh minh họa trong nội dung (section_image_prompts):
- Đặt chính xác số lượng thẻ <img data-ai-img="N"> trong content khớp với độ dài mảng section_image_prompts
- N đánh số từ 1, tăng dần, tương ứng với section_image_prompts có cùng index (1-based)
- Đặt <img> tại vị trí minh họa hợp lý (giữa các section, sau heading)
- Ví dụ: nếu section_image_prompts có 3 phần tử thì content phải có đúng 3 thẻ <img data-ai-img="1">, <img data-ai-img="2">, <img data-ai-img="3">

Ví dụ image_prompt tốt:
- "professional canvas photo print 20x30cm stretched on wooden frame, vibrant colors, studio photography"
- "beautiful photo calendar 2026 Vietnamese style, desk calendar, high quality print"
- "photo book hardcover album wedding memories, luxury print quality"

Sau khi tạo xong, trả lời ngắn gọn bằng tiếng Việt xác nhận đã tạo."""


# ── Chat (tool-calling) for free-form drafting ─────────────────────────────────


TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "create_product_draft",
            "description": "Tạo draft sản phẩm in ảnh đầy đủ thông tin (chưa active, admin xem và duyệt)",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Tên sản phẩm đầy đủ"},
                    "price": {"type": "number", "description": "Giá bán (VND)"},
                    "sale_price": {"type": "number", "description": "Giá sale nếu có khuyến mãi"},
                    "category_slug": {"type": "string", "description": "Slug danh mục, ví dụ: canvas, lich-anh, photobook, khung-anh"},
                    "short_description": {"type": "string", "description": "Mô tả ngắn 1-2 câu hấp dẫn"},
                    "content": {"type": "string", "description": "Nội dung HTML đầy đủ: công dụng, chất liệu, kích thước, quy trình in, ưu điểm"},
                    "seo_title": {"type": "string", "description": "Tiêu đề SEO tối đa 60 ký tự"},
                    "seo_description": {"type": "string", "description": "Mô tả SEO tối đa 160 ký tự"},
                    "image_prompt": {"type": "string", "description": "English prompt for product photo, e.g. 'canvas photo print 20x30cm wooden frame high quality photography studio'},"},
                },
                "required": ["name", "price", "category_slug", "short_description", "content", "image_prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_post_draft",
            "description": "Tạo draft bài viết / tin tức đầy đủ nội dung (chưa publish). Bao gồm cover_image_prompt và 2-4 section_image_prompts để AI sinh ảnh minh họa.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Tiêu đề bài viết hấp dẫn"},
                    "summary": {"type": "string", "description": "Tóm tắt 2-3 câu"},
                    "content": {"type": "string", "description": "Nội dung HTML đầy đủ với heading, đoạn, danh sách, và 2-4 thẻ <img data-ai-img=\"N\"> tại vị trí minh họa"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "Tags liên quan"},
                    "seo_title": {"type": "string", "description": "Tiêu đề SEO tối đa 60 ký tự"},
                    "seo_description": {"type": "string", "description": "Mô tả SEO tối đa 160 ký tự"},
                    "cover_image_prompt": {"type": "string", "description": "English prompt for cover image"},
                    "section_image_prompts": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "prompt": {"type": "string", "description": "English prompt for this section image"},
                                "alt": {"type": "string", "description": "Tiếng Việt alt text cho ảnh"},
                            },
                        },
                        "description": "2-4 minh họa cho các section, khớp với <img data-ai-img> trong content",
                    },
                },
                "required": ["title", "summary", "content", "cover_image_prompt", "section_image_prompts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_page_draft",
            "description": "Tạo draft trang CMS đầy đủ nội dung (chưa publish)",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "path": {"type": "string", "description": "URL path, ví dụ: /gioi-thieu"},
                    "summary": {"type": "string", "description": "Tóm tắt ngắn"},
                    "content": {"type": "string", "description": "Nội dung HTML đầy đủ"},
                },
                "required": ["title", "path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_category_draft",
            "description": "Tạo danh mục sản phẩm mới",
            "parameters": {
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Tên danh mục hiển thị"},
                    "slug": {"type": "string", "description": "Slug URL"},
                    "image_prompt": {"type": "string", "description": "English prompt for category image"},
                },
                "required": ["label", "image_prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_banner_draft",
            "description": "Tạo banner quảng cáo (chưa active)",
            "parameters": {
                "type": "object",
                "properties": {
                    "alt": {"type": "string", "description": "Mô tả / alt text banner"},
                    "order": {"type": "integer", "description": "Thứ tự hiển thị"},
                    "image_prompt": {"type": "string", "description": "English prompt for banner image, wide format"},
                },
                "required": ["alt", "image_prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_hero_draft",
            "description": "Tạo hero statement (text nổi bật trang chủ)",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Tiêu đề ngắn gọn, ấn tượng"},
                    "description": {"type": "string", "description": "Mô tả 1-2 câu bổ sung"},
                    "order": {"type": "integer"},
                },
                "required": ["title", "description"],
            },
        },
    },
]


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    messages: list[ChatMessage]


class CreatedItem(BaseModel):
    type: str
    id: str
    name: str
    admin_url: str
    draft_data: dict


class ChatResponse(BaseModel):
    reply: str
    created_items: list[CreatedItem] = []


async def _replace_inline_images(content: str, section_images: list[str], alts: list[str]) -> str:
    """Replace parsed image placeholders, escaping generated attribute values."""
    parser = _InlineImageReplacer(section_images, alts)
    parser.feed(content)
    parser.close()
    return "".join(parser.parts)


class _InlineImageReplacer(HTMLParser):
    def __init__(self, urls: list[str], alts: list[str]) -> None:
        super().__init__(convert_charrefs=False)
        self.urls = urls
        self.alts = alts
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        indices = [value for key, value in attrs if key == "data-ai-img"]
        if tag == "img" and indices:
            if len(indices) != 1 or not indices[0] or not re.fullmatch(r"[1-4]", indices[0]):
                return
            idx = int(indices[0]) - 1
            if idx < len(self.urls) and self.urls[idx] and _safe_image_url(self.urls[idx]):
                alt = self.alts[idx] if idx < len(self.alts) and self.alts[idx] else "Hình minh họa"
                self.parts.append(f'<img src="{html.escape(self.urls[idx], quote=True)}" alt="{html.escape(alt, quote=True)}">')
            return
        self.parts.append(self.get_starttag_text())

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        self.parts.append(f"</{tag}>")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def handle_entityref(self, name: str) -> None:
        self.parts.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.parts.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        self.parts.append(f"<!--{data}-->")


def _safe_image_url(url: str) -> bool:
    # URLs are returned by our storage helper, never fetched from generated JSON.
    if not isinstance(url, str) or any(ord(c) <= 32 for c in url) or "\\" in url:
        return False
    if url.startswith("/") and not url.startswith("//"):
        return True
    parsed = urlsplit(url)
    return parsed.scheme in {"https", "http"} and bool(parsed.hostname) and not parsed.username and not parsed.password


async def _build_post_doc(args: dict[str, Any], now: datetime) -> tuple[dict, CreatedItem | None]:
    """Create a post doc from tool args, generating cover + inline images via Vertex."""
    title = str(args.get("title", "")).strip()
    slug = _slugify(title)
    tags = [str(t) for t in args.get("tags", [])]

    cover_image = await _generate_image_via_vertex(str(args.get("cover_image_prompt", f"blog post cover {title}")))
    section_prompts = args.get("section_image_prompts") or []
    section_urls: list[str] = []
    section_alts: list[str] = []
    for item in section_prompts[:4]:
        if isinstance(item, dict):
            section_urls.append(await _generate_image_via_vertex(str(item.get("prompt", "")), size=INLINE_IMAGE_SIZE))
            section_alts.append(str(item.get("alt", "")))
        else:
            section_urls.append("")
            section_alts.append("")
    content = await _replace_inline_images(str(args.get("content", "")), section_urls, section_alts)

    doc = {
        "title": title,
        "slug": slug,
        "summary": str(args.get("summary", "")),
        "content": content,
        "cover_image": cover_image,
        "tags": tags,
        "is_published": False,
        "order": 0,
        "seo_title": str(args.get("seo_title", ""))[:70],
        "seo_description": str(args.get("seo_description", ""))[:160],
        "focus_keyword": "",
        "created_at": now,
        "updated_at": now,
    }
    return doc, None


async def _execute_tool(tool_name: str, args: dict[str, Any], db: AsyncIOMotorDatabase) -> CreatedItem | None:
    now = datetime.now(UTC)

    if tool_name == "create_product_draft":
        name = str(args.get("name", "")).strip()
        slug = _slugify(name)
        image_prompt = str(args.get("image_prompt", f"product photo {name} Vietnamese print shop"))
        image_url = await _generate_image_via_vertex(image_prompt)
        doc = {
            "name": name,
            "slug": slug,
            "category_slug": str(args.get("category_slug", "san-pham")).strip(),
            "price": float(args.get("price", 0)),
            "sale_price": float(args["sale_price"]) if args.get("sale_price") else None,
            "image_url": image_url,
            "image_urls": [image_url] if image_url else [],
            "short_description": str(args.get("short_description", "")),
            "content": str(args.get("content", "")),
            "is_active": False,
            "is_featured": False,
            "order": 0,
            "extra_options": [],
            "tags": [],
            "seo_title": str(args.get("seo_title", ""))[:70],
            "seo_description": str(args.get("seo_description", ""))[:160],
            "focus_keyword": "",
            "allow_online_order": True,
            "pricing_mode": "retail",
            "created_at": now,
        }
        result = await db["products"].insert_one(doc)
        doc["_id"] = result.inserted_id
        return CreatedItem(
            type="product", id=str(result.inserted_id), name=name,
            admin_url="/admin/products",
            draft_data={
                "id": str(result.inserted_id),
                "name": doc["name"], "slug": doc["slug"],
                "category_slug": doc["category_slug"],
                "price": doc["price"], "sale_price": doc["sale_price"],
                "image_url": doc["image_url"], "image_urls": doc["image_urls"],
                "short_description": doc["short_description"],
                "content": doc["content"],
                "is_active": False, "is_featured": False, "order": 0,
                "extra_options": [], "tags": [],
                "seo_title": doc["seo_title"], "seo_description": doc["seo_description"],
                "focus_keyword": "", "allow_online_order": True, "pricing_mode": "retail",
            },
        )

    if tool_name == "create_post_draft":
        doc, _ = await _build_post_doc(args, now)
        result = await db["posts"].insert_one(doc)
        return CreatedItem(
            type="post", id=str(result.inserted_id), name=doc["title"],
            admin_url="/admin/tin-tuc",
            draft_data={
                "id": str(result.inserted_id),
                "slug": doc["slug"], "title": doc["title"],
                "summary": doc["summary"], "content": doc["content"],
                "cover_image": doc["cover_image"],
                "tags": doc["tags"], "is_published": False, "order": 0,
                "seo_title": doc["seo_title"], "seo_description": doc["seo_description"],
                "focus_keyword": "",
            },
        )

    if tool_name == "create_page_draft":
        title = str(args.get("title", "")).strip()
        path = str(args.get("path", "")).strip()
        if not path.startswith("/"):
            path = f"/{path}"
        slug = _slugify(title)
        doc = {
            "title": title, "slug": slug, "path": path,
            "summary": str(args.get("summary", "")),
            "content": str(args.get("content", "")),
            "is_published": False, "order": 0,
            "created_at": now,
        }
        result = await db["pages"].insert_one(doc)
        return CreatedItem(
            type="page", id=str(result.inserted_id), name=title,
            admin_url="/admin/pages",
            draft_data={
                "id": str(result.inserted_id),
                "slug": slug, "path": path, "title": title,
                "summary": doc["summary"], "content": doc["content"],
                "is_published": False, "order": 0,
            },
        )

    if tool_name == "create_category_draft":
        label = str(args.get("label", "")).strip()
        slug = str(args.get("slug", "")).strip() or _slugify(label)
        image_prompt = str(args.get("image_prompt", f"product category {label} Vietnamese print shop"))
        img = await _generate_image_via_vertex(image_prompt, size="1200x800")
        doc = {"label": label, "slug": slug, "img": img, "order": 0, "created_at": now}
        result = await db["categories"].insert_one(doc)
        return CreatedItem(
            type="category", id=str(result.inserted_id), name=label,
            admin_url="/admin/categories",
            draft_data={"id": str(result.inserted_id), "label": label, "slug": slug, "img": img, "order": 0},
        )

    if tool_name == "create_banner_draft":
        alt = str(args.get("alt", "")).strip()
        image_prompt = str(args.get("image_prompt", f"banner {alt} Vietnamese print shop promotional"))
        img = await _generate_image_via_vertex(image_prompt, size="1920x600")
        doc = {"alt": alt, "img": img, "order": int(args.get("order", 99)), "is_active": False, "created_at": now}
        result = await db["banners"].insert_one(doc)
        return CreatedItem(
            type="banner", id=str(result.inserted_id), name=alt,
            admin_url="/admin/banners",
            draft_data={"id": str(result.inserted_id), "alt": alt, "img": img, "order": doc["order"], "is_active": False},
        )

    if tool_name == "create_hero_draft":
        title = str(args.get("title", "")).strip()
        doc = {
            "title": title,
            "description": str(args.get("description", "")),
            "order": int(args.get("order", 99)),
            "created_at": now,
        }
        result = await db["hero_statements"].insert_one(doc)
        return CreatedItem(
            type="hero", id=str(result.inserted_id), name=title,
            admin_url="/admin/hero",
            draft_data={"id": str(result.inserted_id), "title": title, "description": doc["description"], "order": doc["order"]},
        )

    return None


@router.post("/chat", response_model=ChatResponse)
async def ai_chat(
    payload: ChatRequest,
    db: AsyncIOMotorDatabase = Depends(get_db),
    _current_admin: str = Depends(require_admin),
) -> ChatResponse:
    if not payload.messages:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="messages cannot be empty.")

    client = _make_client()
    openai_messages: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]
    for msg in payload.messages:
        if msg.role in ("user", "assistant"):
            openai_messages.append({"role": msg.role, "content": msg.content})

    created_items: list[CreatedItem] = []
    reply = ""

    try:
        response = await client.chat.completions.create(
            model=settings.ai_model,
            messages=openai_messages,
            tools=TOOLS,
            tool_choice="auto",
            max_tokens=4000,
        )
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"AI service error: {exc}") from exc

    message = response.choices[0].message

    if message.tool_calls:
        tool_results: list[dict] = []
        for tool_call in message.tool_calls:
            try:
                args = json.loads(tool_call.function.arguments)
            except json.JSONDecodeError:
                args = {}
            item = await _execute_tool(tool_call.function.name, args, db)
            if item:
                created_items.append(item)
            tool_results.append({
                "role": "tool",
                "tool_call_id": tool_call.id,
                "content": json.dumps({"success": True, "id": item.id if item else None}, ensure_ascii=False),
            })

        assistant_msg: dict = {"role": "assistant", "content": message.content or ""}
        if message.tool_calls:
            assistant_msg["tool_calls"] = [
                {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                for tc in message.tool_calls
            ]
        follow_up_messages = openai_messages + [assistant_msg] + tool_results
        try:
            follow_up = await client.chat.completions.create(
                model=settings.ai_model,
                messages=follow_up_messages,
                max_tokens=300,
            )
            reply = follow_up.choices[0].message.content or ""
        except Exception:
            reply = f"Đã tạo {len(created_items)} mục thành công. Xem bên dưới để chỉnh sửa và đăng."
    else:
        reply = message.content or ""

    return ChatResponse(reply=reply, created_items=created_items)


# ── Generate a single post draft (fill-the-form flow) ──────────────────────────


POST_IMAGE_TIMEOUT_SECONDS = 60.0
POST_TOTAL_TIMEOUT_SECONDS = 100.0


class GeneratePostRequest(BaseModel):
    topic: str = Field(min_length=1, max_length=300)
    keywords: list[str] = Field(default_factory=list, max_length=10)
    tone: str = Field(default="thân thiện", max_length=50)
    instructions: str = Field(default="", max_length=6000)
    inline_image_count: int = Field(default=3, ge=1, le=4, strict=True)


class GeneratePostResponse(BaseModel):
    post: dict
    cover_image: str | None = None
    image_count: int = 0
    reply: str = ""
    validation_checks: list[str] = Field(default_factory=list)


# In-process execution, not a durable queue: restarts can abandon pending jobs.
# Polling reconciles those jobs after ten minutes; there are no automatic retries.
POST_JOB_TOTAL_TIMEOUT_SECONDS = 240.0
_post_job_semaphore = asyncio.Semaphore(2)


class PostJobResponse(BaseModel):
    id: str
    status: str
    result: GeneratePostResponse | None = None
    error: str | None = None


class PostJobAccepted(BaseModel):
    id: str
    status: str


async def _run_post_job(job_id: str, payload: GeneratePostRequest, db: AsyncIOMotorDatabase) -> None:
    collection = db["ai_post_jobs"]
    try:
        # Include semaphore wait in the total cap; queued work cannot wait forever.
        async with asyncio.timeout(POST_JOB_TOTAL_TIMEOUT_SECONDS):
            async with _post_job_semaphore:
                claimed = await collection.update_one(
                    {"_id": job_id, "status": "pending"},
                    {"$set": {"status": "running", "updated_at": datetime.now(UTC)}},
                )
                if not claimed.matched_count:
                    return
                result = await _generate_post_draft(payload, text_timeout=90.0, image_timeout=120.0)
                await collection.update_one(
                    {"_id": job_id, "status": "running"},
                    {"$set": {"status": "succeeded", "result": result.model_dump(), "updated_at": datetime.now(UTC)}},
                )
    except Exception as exc:
        # Never serialize arbitrary provider/HTTP exception details, URLs or secrets.
        error = (
            "AI article generation timed out. Please retry; no article was published."
            if isinstance(exc, TimeoutError) else
            "AI article generation failed. Please retry or check AI provider/storage configuration. No article was published."
        )
        await collection.update_one(
            {"_id": job_id, "status": {"$in": ["pending", "running"]}},
            {"$set": {"status": "failed", "error": error, "updated_at": datetime.now(UTC)}},
        )


@router.post("/post-jobs", response_model=PostJobAccepted, status_code=202)
async def create_post_job(
    payload: GeneratePostRequest,
    background_tasks: BackgroundTasks,
    db: AsyncIOMotorDatabase = Depends(get_db),
    current_admin: str = Depends(require_admin),
) -> PostJobAccepted:
    if not settings.ai_api_key:
        raise HTTPException(503, "AI service is not configured (missing ai_api_key).")
    collection = db["ai_post_jobs"]
    # Best-effort admission control, not an atomic/global concurrency guarantee.
    active = await collection.find({"owner": current_admin, "status": {"$in": ["pending", "running"]}}).to_list(length=2)
    if len(active) >= 2:
        raise HTTPException(429, "Two article jobs are already active. Please wait or poll their status.")
    job_id = str(uuid4())
    now = datetime.now(UTC)
    await collection.insert_one({
        "_id": job_id, "owner": current_admin, "status": "pending",
        "created_at": now, "updated_at": now, "expires_at": now + timedelta(hours=24),
    })
    background_tasks.add_task(_run_post_job, job_id, payload, db)
    return PostJobAccepted(id=job_id, status="pending")


@router.get("/post-jobs/{job_id}", response_model=PostJobResponse)
async def get_post_job(
    job_id: str,
    db: AsyncIOMotorDatabase = Depends(get_db),
    current_admin: str = Depends(require_admin),
) -> PostJobResponse:
    collection = db["ai_post_jobs"]
    query = {"_id": job_id, "owner": current_admin}
    job = await collection.find_one(query)
    now = datetime.now(UTC)
    # Motor's default codec returns naive UTC datetimes.
    if not job or job["expires_at"].replace(tzinfo=UTC) <= now:
        raise HTTPException(404, "Article job not found or expired.")
    if job["status"] in {"pending", "running"} and job["created_at"].replace(tzinfo=UTC) < now - timedelta(minutes=10):
        await collection.update_one(
            {**query, "status": {"$in": ["pending", "running"]}},
            {"$set": {"status": "failed", "error": "Article job was interrupted or expired. Please submit a new job.", "updated_at": now}},
        )
        job = await collection.find_one(query)
    return PostJobResponse(id=job_id, status=job["status"], result=job.get("result"), error=job.get("error"))


@router.post("/generate-post", response_model=GeneratePostResponse)
async def generate_post(
    payload: GeneratePostRequest,
    _current_admin: str = Depends(require_admin),
) -> GeneratePostResponse:
    if not settings.ai_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="AI service is not configured (missing ai_api_key).",
        )
    try:
        async with asyncio.timeout(POST_TOTAL_TIMEOUT_SECONDS):
            return await _generate_post_draft(payload)
    except TimeoutError as exc:
        raise HTTPException(
            status_code=502,
            detail="AI article generation timed out. Please retry; no article was published.",
        ) from exc


async def _generate_post_draft(
    payload: GeneratePostRequest, *, text_timeout: float | None = None, image_timeout: float | None = None,
) -> GeneratePostResponse:
    text_timeout = TEXT_TIMEOUT_SECONDS if text_timeout is None else text_timeout
    image_timeout = POST_IMAGE_TIMEOUT_SECONDS if image_timeout is None else image_timeout
    keywords = ", ".join(payload.keywords) if payload.keywords else "in ảnh, hướng dẫn, khổ ảnh"
    user_prompt = article_prompt(
        payload.topic, keywords, payload.tone, payload.instructions, payload.inline_image_count,
    )
    try:
        # Both flows are bounded and must not multiply provider spending via retries.
        client = _make_client().with_options(max_retries=0, timeout=text_timeout)
        async with asyncio.timeout(text_timeout):
            response = await client.chat.completions.create(
                model=settings.ai_model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                max_tokens=4000,
                temperature=0.7,
            )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="AI text provider failed or timed out. Please retry or check AI configuration.",
        ) from exc

    try:
        raw = response.choices[0].message.content
        if not isinstance(raw, str):
            raise ValueError("missing text response")
        article = validate_article(json.loads(_strip_code_fence(raw)), payload.inline_image_count)
    except (ValueError, TypeError, AttributeError, IndexError, ValidationError) as exc:
        raise HTTPException(
            status_code=502,
            detail="AI returned an invalid article (JSON, required fields, safe HTML or image placeholders). Please retry or simplify instructions. No images were requested.",
        ) from exc

    try:
        urls = await required_images(
            article, _generate_image_via_vertex, _safe_image_url,
            COVER_IMAGE_SIZE, INLINE_IMAGE_SIZE, image_timeout,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="AI image generation or image storage failed or timed out. Please retry or check image provider/storage configuration. No article was published.",
        ) from exc

    cover_image, *section_urls = urls
    content = await _replace_inline_images(article.content, section_urls, [item.alt for item in article.section_image_prompts])
    post = {
        "slug": _slugify(article.title),
        "title": article.title,
        "summary": article.summary,
        "content": content,
        "cover_image": cover_image,
        "tags": article.tags,
        "is_published": False,
        "order": 0,
        "seo_title": article.seo_title[:70],
        "seo_description": article.seo_description[:160],
        "focus_keyword": article.focus_keyword[:100],
    }
    return GeneratePostResponse(
        post=post,
        cover_image=cover_image,
        image_count=len(urls),
        reply="Đã tạo bài viết nháp. Hãy xem lại nội dung và ảnh trước khi lưu.",
        validation_checks=[
            "Required article fields and JSON types validated.",
            "Safe HTML with nonempty heading and paragraph validated.",
            "Exact requested image prompts and unique placeholders validated.",
            "All cover and inline images newly generated and stored.",
            "Draft only; admin must review factual claims and instruction/image relevance before publishing.",
        ],
    )
