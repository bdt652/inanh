# AI article drafts

## Scope

Admin news drafting uses the existing FastAPI AI service and configured OpenAI-compatible text/image provider. It creates new AI illustrations, stores them through the existing image storage backend (R2 in production), and fills an unpublished article form. The admin must explicitly save and publish after review. FE, BE and MongoDB hosting are unchanged.

## Configuration

Backend settings: `AI_BASE_URL`, `AI_API_KEY`, `AI_MODEL`, `AI_IMAGE_MODEL`. Keep credentials in the existing private runtime secret configuration, never in Git or `NEXT_PUBLIC_*`. The configured provider must support chat completions and `/images/generations` returning base64 image data. No provider URL downloads are required. Generation consumes the provider's billed quota; R2 free storage does not include AI generation.

Production uses 9router at `http://192.168.110.104:20128/v1`, text model `cx/gpt-6.1-sol` and image model `cx/gpt-image-2.5`. Do not infer image support solely from `/models`: the image model can work even when absent from that listing. A controlled real generation produced one cover and one inline illustration through these models; the old `cc/agentgw.cloud` text model returned `model_not_found`.

## Workflow

1. Open `/admin/tin-tuc` and the AI generation controls.
2. Enter the topic, keywords, tone and detailed instructions. Select 1–4 inline illustrations; one additional cover is generated.
3. Generate once and wait for the result. Invalid structure or a missing required image is an error, not a successful complete article.
4. Review the returned structure checks, text, image relevance, claims, prices, links, spelling and rights. Structural checks are not proof of semantic prompt compliance or factual accuracy.
5. Save as a draft. Read the saved article back and preview before explicitly publishing.

## Operational limits

The admin UI submits once to `/admin/ai/post-jobs` and polls the owner-scoped job status. Results are stored in MongoDB, while execution uses the API process, not a durable queue with restart recovery. Do not redeploy/restart the API while generation is active. Interrupted or stale jobs fail rather than automatically repeating billable requests. The legacy synchronous `/admin/ai/generate-post` endpoint remains for compatibility.

A closed tab, proxy timeout or failed provider request does not mean that provider work stopped or no charges occurred. Do not immediately repeat generation after an uncertain network result. A failed multi-image generation can leave already stored illustrations on R2; automatic orphan deletion, resumable execution and provider-wide cost budgets are not implemented by this feature.

Never use AI illustrations as proof of actual product appearance or service results. Do not upload private customer photos to the generation provider without a separately approved consent and data-handling policy.

## Verification

Offline backend tests use mocked text/image responses and storage. Frontend checks validate the actual API payload and generated-draft UI contract. These do not establish live provider compatibility, R2 writes, authenticated production behavior or production deployment; verify those separately with approved runtime access and a controlled billable generation.
