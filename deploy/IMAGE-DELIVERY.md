# Public image delivery

Public originals remain unchanged in R2. Next.js serves responsive derivatives with WebP and existing quality 90 for banners/products. WebP is deliberately preferred over AVIF: controlled production cache misses for the same 1920px banner took about 9.13s for AVIF versus 1.99s for WebP. This is a measured example, not a latency guarantee; WebP can transfer more bytes.

The homepage relies on Next Image's responsive priority preload for the first banner. Do not manually preload a different width/quality variant: it adds work without warming the actual browser-selected variant.

Homepage banners and product cards use `FeedbackImage` within positioned, size-reserving frames. A decorative, reduced-motion-aware placeholder sits behind the image while it loads; it does not hide a successfully downloaded image while waiting for hydration. On failure, show an explicit retry control. Only a user click retries, using the unchanged original URL without optimization to bypass a failing optimizer; there is no automatic retry or cache-busting query. Inactive banner slides are inert so hidden retry controls do not intercept input. Product cards render visibly before hydration rather than depending on an intersection animation.

Scope: feedback applies to homepage banners and product grids, not every image on the site. Original delivery, authorization, cache retention, and R2 storage behavior are unchanged.

Regression gate: `cd apps/web && pnpm test:media && pnpm test:ai-post && pnpm lint && pnpm build`.

After release, verify fresh desktop/mobile navigation and decoded images. Simulate a failed optimizer separately from a failed original: retry should request the original, succeed when the original is available, and continue showing feedback if the original also fails. Restore browser interception/throttling after testing. Compare controlled cold/warm responses with negotiated MIME types; never purge the entire production cache just to benchmark.
