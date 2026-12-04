"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import dynamic from "next/dynamic";

import AdminModal from "../AdminModal";
import AdminNeedLogin from "../AdminNeedLogin";
import AdminShell from "../AdminShell";
import ConfirmActionModal from "../ConfirmActionModal";
import TagInput from "../TagInput";
import { createPost, deletePost, generatePostByAi, listPosts, updatePost, uploadImage } from "../api";
import type { GeneratePostResult } from "../api";
import type { PostRecord, PostUpsert } from "../types";
import { useAdminToken } from "../useAdminToken";

const PageContentEditor = dynamic(() => import("../PageContentEditor"), {
  ssr: false,
  loading: () => <p className="text-xs text-stone-500">Đang tải trình soạn thảo...</p>,
});

const EMPTY_FORM: PostUpsert = {
  slug: "",
  title: "",
  summary: "",
  content: "",
  cover_image: null,
  is_published: false,
  tags: [],
  order: 0,
  seo_title: "",
  seo_description: "",
  focus_keyword: "",
};

function sortByOrder(items: PostRecord[]): PostRecord[] {
  return [...items].sort((a, b) => a.order - b.order);
}

function slugify(raw: string): string {
  return raw
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .trim()
    .replace(/[^a-z0-9\s-]/g, "")
    .replace(/\s+/g, "-")
    .replace(/-+/g, "-");
}

export default function AdminPostsPage() {
  const { token, logout } = useAdminToken();
  const [posts, setPosts] = useState<PostRecord[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [modalOpen, setModalOpen] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<PostUpsert>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [pendingDeleteId, setPendingDeleteId] = useState<string | null>(null);
  const [uploadingCover, setUploadingCover] = useState(false);
  const coverInputRef = useRef<HTMLInputElement | null>(null);

  const [aiOpen, setAiOpen] = useState(false);
  const [aiTopic, setAiTopic] = useState("");
  const [aiKeywords, setAiKeywords] = useState("");
  const [aiTone, setAiTone] = useState("thân thiện");
  const [aiInstructions, setAiInstructions] = useState("");
  const [aiInlineImageCount, setAiInlineImageCount] = useState(3);
  const [aiGenerating, setAiGenerating] = useState(false);
  const [aiError, setAiError] = useState("");
  const [aiValidationChecks, setAiValidationChecks] = useState<string[] | null>(null);
  const aiGeneratingRef = useRef(false);

  useEffect(() => {
    if (!token) return;
    listPosts(token)
      .then((data) => setPosts(sortByOrder(data)))
      .catch((err) => setError(err instanceof Error ? err.message : "Không tải được danh sách tin tức."))
      .finally(() => setLoaded(true));
  }, [token]);

  const editing = useMemo(() => Boolean(editingId), [editingId]);

  const resetModal = () => {
    setForm(EMPTY_FORM);
    setAiValidationChecks(null);
    setEditingId(null);
    setModalOpen(false);
  };

  const handleOpenCreate = () => {
    setError("");
    setNotice("");
    setAiValidationChecks(null);
    setForm(EMPTY_FORM);
    setEditingId(null);
    setModalOpen(true);
  };

  const handleOpenEdit = (post: PostRecord) => {
    setError("");
    setNotice("");
    setAiValidationChecks(null);
    setEditingId(post.id);
    setForm({
      slug: post.slug,
      title: post.title,
      summary: post.summary,
      content: post.content,
      cover_image: post.cover_image,
      is_published: post.is_published,
      tags: post.tags,
      order: post.order,
      seo_title: post.seo_title ?? "",
      seo_description: post.seo_description ?? "",
      focus_keyword: post.focus_keyword ?? "",
    });
    setModalOpen(true);
  };

  const handleSave = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!token) return;

    const payload: PostUpsert = {
      ...form,
      slug: slugify(form.slug || form.title),
      order: Math.max(0, form.order),
    };

    if (!payload.slug || !payload.title.trim()) {
      setError("Slug và tiêu đề là bắt buộc.");
      return;
    }

    setSaving(true);
    setError("");
    setNotice("");
    try {
      if (editingId) {
        const updated = await updatePost(token, editingId, payload);
        setPosts((prev) => sortByOrder(prev.map((item) => (item.id === updated.id ? updated : item))));
        setNotice("Đã cập nhật tin tức.");
      } else {
        const created = await createPost(token, payload);
        setPosts((prev) => sortByOrder([...prev, created]));
        setNotice("Đã tạo tin tức.");
      }
      resetModal();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không lưu được tin tức.");
    } finally {
      setSaving(false);
    }
  };

  const requestDelete = (id: string) => {
    setPendingDeleteId(id);
  };

  const handleDelete = async () => {
    if (!token || !pendingDeleteId) return;
    setDeleting(true);
    setError("");
    setNotice("");
    try {
      await deletePost(token, pendingDeleteId);
      setPosts((prev) => prev.filter((item) => item.id !== pendingDeleteId));
      setNotice("Đã xóa tin tức.");
      setPendingDeleteId(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể xóa tin tức.");
    } finally {
      setDeleting(false);
    }
  };

  const handleOpenAi = () => {
    if (aiGeneratingRef.current) return;
    setError("");
    setNotice("");
    setAiError("");
    setAiValidationChecks(null);
    setAiOpen(true);
  };

  const handleCloseAi = () => {
    if (!aiGeneratingRef.current) setAiOpen(false);
  };

  const handleGenerateAi = async () => {
    if (!token || aiGeneratingRef.current) return;
    setError("");
    setNotice("");
    setAiError("");
    setAiValidationChecks(null);
    if (!aiTopic.trim()) {
      setAiError("Vui lòng nhập chủ đề bài viết.");
      return;
    }
    if (aiInstructions.length > 6000 || !Number.isInteger(aiInlineImageCount) || aiInlineImageCount < 1 || aiInlineImageCount > 4) {
      setAiError("Hướng dẫn tối đa 6000 ký tự; chọn từ 1 đến 4 ảnh trong bài.");
      return;
    }
    aiGeneratingRef.current = true;
    setAiGenerating(true);
    try {
      const keywords = aiKeywords
        .split(",")
        .map((k) => k.trim())
        .filter(Boolean);
      const result: GeneratePostResult = await generatePostByAi(token, {
        topic: aiTopic.trim(),
        keywords: keywords.length ? keywords : undefined,
        tone: aiTone.trim() || undefined,
        instructions: aiInstructions.trim(),
        inline_image_count: aiInlineImageCount,
      });
      const aiPost = result.post;
      setForm({
        slug: aiPost.slug ?? "",
        title: aiPost.title ?? "",
        summary: aiPost.summary ?? "",
        content: aiPost.content ?? "",
        cover_image: aiPost.cover_image ?? null,
        is_published: false,
        tags: aiPost.tags ?? [],
        order: 0,
        seo_title: aiPost.seo_title ?? "",
        seo_description: aiPost.seo_description ?? "",
        focus_keyword: aiPost.focus_keyword ?? "",
      });
      setEditingId(null);
      setAiOpen(false);
      setModalOpen(true);
      setAiValidationChecks(result.validation_checks ?? []);
      setAiTopic("");
      setAiKeywords("");
      setAiInstructions("");
      setNotice(
        `AI đã điền nội dung vào biểu mẫu${result.image_count ? ` (${result.image_count} ảnh)` : ""}; chưa lưu, chưa xuất bản. Hãy kiểm tra trước khi lưu.`,
      );
    } catch (err) {
      setAiError(err instanceof Error ? err.message : "Không thể tạo bài viết bằng AI.");
    } finally {
      aiGeneratingRef.current = false;
      setAiGenerating(false);
    }
  };

  const handleUploadCover = async (file: File) => {
    if (!token) return;
    setUploadingCover(true);
    try {
      const uploaded = await uploadImage(token, file, "cover");
      setForm((prev) => ({ ...prev, cover_image: uploaded.url }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không thể upload ảnh bìa.");
    } finally {
      setUploadingCover(false);
      if (coverInputRef.current) coverInputRef.current.value = "";
    }
  };

  const handleUploadContentImage = async (file: File): Promise<string> => {
    if (!token) throw new Error("Chưa đăng nhập.");
    const uploaded = await uploadImage(token, file, "content");
    return uploaded.url;
  };

  if (!token) return <AdminNeedLogin />;

  return (
    <AdminShell
      title="Tin tức"
      subtitle="Quản lý tin tức — hiển thị tại /tin-tuc."
      onLogout={logout}
      actions={
        <>
          <button
            type="button"
            onClick={handleOpenAi}
            disabled={aiGenerating}
            className="rounded-xl bg-violet-600 px-4 py-2 text-xs font-semibold text-white hover:bg-violet-700"
          >
            ✨ Tạo bằng AI
          </button>
          <button
            type="button"
            onClick={handleOpenCreate}
            className="rounded-xl bg-emerald-600 px-4 py-2 text-xs font-semibold text-white"
          >
            Thêm tin tức
          </button>
        </>
      }
    >
      {error && <p className="rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-600">{error}</p>}
      {notice && (
        <p className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-2 text-sm text-emerald-700">
          {notice}
        </p>
      )}

      <section className="space-y-3 rounded-2xl border border-stone-200 bg-white p-5 shadow-sm">
        <p className="text-sm text-stone-500">{loaded ? `${posts.length} tin tức` : "Đang tải..."}</p>
        <div className="grid gap-3">
          {posts.map((post) => (
            <article key={post.id} className="rounded-xl border border-stone-200 bg-stone-50 p-4">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <p className="text-sm font-semibold text-stone-900">{post.title}</p>
                  <p className="text-xs text-stone-500">
                    /tin-tuc/{post.slug} · order {post.order} ·{" "}
                    {post.is_published ? "Đã xuất bản" : "Nháp"}
                  </p>
                </div>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={() => handleOpenEdit(post)}
                    className="rounded-lg border border-stone-300 px-3 py-1 text-xs text-stone-700"
                  >
                    Sửa
                  </button>
                  <button
                    type="button"
                    onClick={() => requestDelete(post.id)}
                    className="rounded-lg border border-red-300 px-3 py-1 text-xs text-red-600"
                  >
                    Xóa
                  </button>
                </div>
              </div>
            </article>
          ))}
          {loaded && posts.length === 0 && <p className="text-sm text-stone-500">Chưa có tin tức nào.</p>}
        </div>
      </section>

      <AdminModal
        open={modalOpen}
        onClose={resetModal}
        title={editing ? "Sửa tin tức" : "Thêm tin tức"}
        description="Nhập đầy đủ thông tin tin tức."
        footer={
          <div className="flex justify-end gap-2">
            <button type="button" onClick={resetModal} className="rounded-xl border border-stone-300 px-4 py-2 text-sm">
              Hủy
            </button>
            <button
              type="submit"
              form="post-editor-form"
              disabled={saving}
              className="rounded-xl bg-stone-900 px-4 py-2 text-sm font-semibold text-white"
            >
              {saving ? "Đang lưu..." : "Lưu"}
            </button>
          </div>
        }
      >
        <form id="post-editor-form" className="space-y-3" onSubmit={handleSave}>
          {aiValidationChecks !== null && (
            <section aria-label="Kiểm tra bài viết AI" className="space-y-2 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-stone-700">
              <p className="font-semibold">Kiểm tra tự động tại thời điểm tạo (quy tắc cố định)</p>
              {aiValidationChecks.length > 0 ? (
                <ul className="list-disc space-y-1 pl-5">
                  {aiValidationChecks.map((check, index) => <li key={`${index}-${check}`}>{check}</li>)}
                </ul>
              ) : <p>Máy chủ không trả về danh sách kiểm tra tự động.</p>}
              <p>Kiểm tra tự động không xác minh sự thật hoặc bảo đảm tuân thủ mọi hướng dẫn. Quản trị viên phải kiểm tra sự thật, mức độ bám sát hướng dẫn và ảnh trước khi lưu hoặc xuất bản.</p>
              <p>Nội dung mới chỉ được điền vào biểu mẫu, chưa lưu và chưa xuất bản. Kết quả kiểm tra không tự cập nhật khi bạn sửa bài.</p>
            </section>
          )}
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Tiêu đề
            <input
              className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={form.title}
              onChange={(event) => setForm((prev) => ({ ...prev, title: event.target.value }))}
              required
            />
          </label>

          <div className="grid gap-3 md:grid-cols-2">
            <label className="grid gap-1 text-sm font-semibold text-stone-700">
              Slug
              <div className="flex gap-2">
                <input
                  className="w-full rounded-xl border border-stone-300 px-3 py-2 text-sm"
                  value={form.slug}
                  onChange={(event) => setForm((prev) => ({ ...prev, slug: event.target.value }))}
                  required
                />
                <button
                  type="button"
                  onClick={() => setForm((prev) => ({ ...prev, slug: slugify(prev.title || prev.slug) }))}
                  className="rounded-xl border border-stone-300 px-3 py-2 text-xs"
                >
                  Tạo slug
                </button>
              </div>
            </label>
            <div className="grid gap-1 text-sm font-semibold text-stone-700">
              Ảnh bìa
              <div className="flex gap-2">
                <input
                  className="w-full rounded-xl border border-stone-300 px-3 py-2 text-sm font-normal"
                  placeholder="https://... hoặc upload bên phải"
                  value={form.cover_image ?? ""}
                  onChange={(event) =>
                    setForm((prev) => ({ ...prev, cover_image: event.target.value || null }))
                  }
                />
                <button
                  type="button"
                  disabled={uploadingCover}
                  onClick={() => coverInputRef.current?.click()}
                  className="shrink-0 rounded-xl border border-stone-300 px-3 py-2 text-xs font-semibold text-stone-700 hover:border-emerald-400 hover:bg-emerald-50 disabled:opacity-50"
                >
                  {uploadingCover ? "Đang tải..." : "Upload"}
                </button>
                <input
                  ref={coverInputRef}
                  type="file"
                  accept="image/*"
                  className="hidden"
                  onChange={(e) => { if (e.target.files?.[0]) void handleUploadCover(e.target.files[0]); }}
                />
              </div>
              {form.cover_image && (
                <div className="relative mt-1 h-32 w-full overflow-hidden rounded-xl border border-stone-200 bg-stone-100">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={form.cover_image} alt="Ảnh bìa" className="h-full w-full object-cover" />
                  <button
                    type="button"
                    onClick={() => setForm((prev) => ({ ...prev, cover_image: null }))}
                    className="absolute right-2 top-2 rounded-lg bg-white/80 px-2 py-0.5 text-xs font-semibold text-red-600 hover:bg-white"
                  >
                    Xóa
                  </button>
                </div>
              )}
            </div>
          </div>

          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Tóm tắt
            <textarea
              className="min-h-20 rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={form.summary}
              onChange={(event) => setForm((prev) => ({ ...prev, summary: event.target.value }))}
            />
          </label>

          <div className="grid gap-2 text-sm font-semibold text-stone-700">
            <span>Nội dung</span>
            <PageContentEditor
              value={form.content}
              onChange={(next) => setForm((prev) => ({ ...prev, content: next }))}
              onUploadImage={handleUploadContentImage}
              placeholder="Soạn nội dung tin tức."
            />
          </div>

          <div className="grid gap-1 text-sm font-semibold text-stone-700">
            Tags
            <TagInput
              tags={form.tags}
              onChange={(next) => setForm((prev) => ({ ...prev, tags: next }))}
              placeholder="in ảnh, hướng dẫn, khổ ảnh..."
              maxTags={10}
            />
            <span className="text-[11px] font-normal text-stone-400">
              Nhập tag rồi Enter hoặc dấu phẩy. Tags dùng làm từ khóa SEO và hiển thị trên tin tức.
            </span>
          </div>

          {/* SEO */}
          <div className="space-y-3 rounded-xl border border-stone-200 bg-stone-50 p-4">
            <p className="text-xs font-bold uppercase tracking-wide text-stone-400">SEO</p>

            <label className="grid gap-1 text-sm font-semibold text-stone-700">
              <div className="flex justify-between">
                <span>Tiêu đề SEO</span>
                <span className={`text-xs font-normal ${form.seo_title.length > 60 ? "text-amber-600" : "text-stone-400"}`}>
                  {form.seo_title.length}/70
                </span>
              </div>
              <input
                className="rounded-xl border border-stone-300 px-3 py-2 text-sm font-normal"
                placeholder={`${form.title || "Tiêu đề tin tức"} | ${typeof window !== "undefined" ? window.location.hostname : "inanh24h.com"}`}
                value={form.seo_title}
                onChange={(e) => setForm((prev) => ({ ...prev, seo_title: e.target.value }))}
                maxLength={70}
              />
              <span className="text-[11px] font-normal text-stone-400">Để trống sẽ dùng tiêu đề tin tức. Lý tưởng: 50–60 ký tự.</span>
            </label>

            <label className="grid gap-1 text-sm font-semibold text-stone-700">
              <div className="flex justify-between">
                <span>Mô tả SEO</span>
                <span className={`text-xs font-normal ${form.seo_description.length > 155 ? "text-amber-600" : "text-stone-400"}`}>
                  {form.seo_description.length}/160
                </span>
              </div>
              <textarea
                className="min-h-16 rounded-xl border border-stone-300 px-3 py-2 text-sm font-normal"
                placeholder={form.summary || "Mô tả ngắn xuất hiện trên Google và mạng xã hội..."}
                value={form.seo_description}
                onChange={(e) => setForm((prev) => ({ ...prev, seo_description: e.target.value }))}
                maxLength={160}
              />
              <span className="text-[11px] font-normal text-stone-400">Để trống sẽ dùng tóm tắt. Lý tưởng: 120–155 ký tự.</span>
            </label>

            <label className="grid gap-1 text-sm font-semibold text-stone-700">
              Từ khóa trọng tâm
              <input
                className="rounded-xl border border-stone-300 px-3 py-2 text-sm font-normal"
                placeholder="vd: in ảnh canvas"
                value={form.focus_keyword}
                onChange={(e) => setForm((prev) => ({ ...prev, focus_keyword: e.target.value }))}
                maxLength={100}
              />
              <span className="text-[11px] font-normal text-stone-400">Từ khóa chính cần có trong tiêu đề và nội dung bài.</span>
            </label>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            <label className="grid gap-1 text-sm font-semibold text-stone-700">
              Thứ tự hiển thị
              <input
                type="number"
                min={0}
                className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
                value={form.order}
                onChange={(event) => setForm((prev) => ({ ...prev, order: Number(event.target.value) || 0 }))}
              />
            </label>
            <label className="flex items-center gap-2 rounded-xl border border-stone-300 px-3 py-2 text-sm font-semibold text-stone-700">
              <input
                type="checkbox"
                checked={form.is_published}
                onChange={(event) => setForm((prev) => ({ ...prev, is_published: event.target.checked }))}
              />
              Xuất bản ngay
            </label>
          </div>
        </form>
      </AdminModal>

      <AdminModal
        open={aiOpen}
        onClose={handleCloseAi}
        title="Tạo bài viết bằng AI"
        description="AI tạo nội dung, SEO và ảnh minh họa mới qua 9router (có thể phát sinh phí theo nhà cung cấp). Kết quả chỉ điền vào biểu mẫu để bạn xem lại, chưa lưu hay xuất bản."
        footer={
          <div className="flex justify-end gap-2">
            <button type="button" onClick={handleCloseAi} disabled={aiGenerating} className="rounded-xl border border-stone-300 px-4 py-2 text-sm disabled:opacity-50">
              Hủy
            </button>
            <button
              type="button"
              onClick={handleGenerateAi}
              disabled={aiGenerating}
              className="rounded-xl bg-violet-600 px-4 py-2 text-sm font-semibold text-white hover:bg-violet-700 disabled:opacity-50"
            >
              {aiGenerating ? "Đang tạo (có thể mất vài phút)..." : "Tạo bài viết"}
            </button>
          </div>
        }
      >
        <fieldset disabled={aiGenerating} aria-busy={aiGenerating} className="min-w-0 space-y-3">
          {aiError && (
            <p className="rounded-xl border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-600">{aiError}</p>
          )}
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Chủ đề bài viết
            <input
              className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={aiTopic}
              onChange={(event) => setAiTopic(event.target.value)}
              placeholder="Ví dụ: Cách chọn khổ ảnh canvas phù hợp"
            />
          </label>
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Từ khóa (cách nhau bằng dấu phẩy)
            <input
              className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={aiKeywords}
              onChange={(event) => setAiKeywords(event.target.value)}
              placeholder="in ảnh canvas, khổ ảnh, quà tặng"
            />
          </label>
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Giọng điệu
            <input
              className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={aiTone}
              onChange={(event) => setAiTone(event.target.value)}
              placeholder="thân thiện"
            />
          </label>
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Hướng dẫn chi tiết
            <textarea
              className="min-h-32 rounded-xl border border-stone-300 px-3 py-2 text-sm font-normal"
              value={aiInstructions}
              onChange={(event) => setAiInstructions(event.target.value)}
              maxLength={6000}
              placeholder="Đối tượng đọc, bố cục, thông tin đã xác minh, điều cần tránh, phong cách ảnh..."
            />
            <span className="text-xs font-normal text-stone-500">{aiInstructions.length}/6000 ký tự</span>
          </label>
          <label className="grid gap-1 text-sm font-semibold text-stone-700">
            Số ảnh trong bài
            <select
              className="rounded-xl border border-stone-300 px-3 py-2 text-sm"
              value={aiInlineImageCount}
              onChange={(event) => setAiInlineImageCount(Number(event.target.value))}
            >
              {[1, 2, 3, 4].map((count) => <option key={count} value={count}>{count} ảnh trong bài</option>)}
            </select>
          </label>
          <p className="text-sm text-stone-600">
            1 ảnh bìa + {aiInlineImageCount} ảnh trong bài, tất cả do AI tạo mới (không lấy ảnh có sẵn).
            Quản trị viên phải kiểm tra sự thật, mức độ bám sát hướng dẫn và ảnh trước khi lưu hoặc xuất bản.
            Nếu tạo thất bại, các chỉnh sửa thủ công hiện có vẫn được giữ nguyên.
          </p>
          {aiGenerating && (
            <p role="status" className="text-xs text-stone-500">
              AI đang tạo nội dung, 1 ảnh bìa + {aiInlineImageCount} ảnh trong bài. Có thể mất vài phút; vui lòng không đóng trang.
            </p>
          )}
        </fieldset>
      </AdminModal>

      <ConfirmActionModal
        open={Boolean(pendingDeleteId)}
        busy={deleting}
        title="Xác nhận xóa tin tức"
        description="Bạn có chắc chắn muốn xóa tin tức này không?"
        confirmLabel="Xóa tin tức"
        onConfirm={() => void handleDelete()}
        onClose={() => setPendingDeleteId(null)}
      />
    </AdminShell>
  );
}
