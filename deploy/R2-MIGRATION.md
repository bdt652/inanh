# R2 migration and operations

Production stores objects in private Cloudflare R2 bucket `homelab` with the
original object keys. MongoDB, order IDs and stored object references are not
rewritten. The `minio` Python package remains an S3 client library; it does not
run a MinIO server.

## Runtime configuration

- `STORAGE_BACKEND=r2`
- `R2_ENDPOINT=https://3323e9e2fa076d264682a14fad54845a.r2.cloudflarestorage.com`
- `R2_BUCKET_NAME=homelab`
- `R2_ACCESS_KEY_ID` and `R2_SECRET_ACCESS_KEY`: Kubernetes Secret `inanh24h-r2`.
- `MEDIA_PUBLIC_BASE_URL=https://inanh24h.com/media`
- Web build: `NEXT_PUBLIC_MEDIA_BASE_URL=https://inanh24h.com/media`.
- Web build: `NEXT_PUBLIC_UPLOAD_MODE=direct`.

`/media/<key>` is proxied by Next.js to the API `/uploads/<key>`, which reads R2.
No Worker, public bucket, DNS change or Cloudflare deployment token is needed.
The API uploads to R2 itself. Browser direct-to-R2 uploads require a separately
configured bucket CORS policy; do not enable presigned mode before testing it.
R2 presigned URLs must retain the S3 API hostname, never a custom domain.

Existing public image behavior is retained. The API's existing `/uploads` route
is public, including any customer image whose key is known. A private R2 bucket
alone does not make the application's proxy private. Introducing authenticated
customer-image delivery is a separate compatibility/security change.

The image URL normalizer maps the known previous media bucket prefix to the new
media base, including image elements rendered through RichContentRenderer.
External bookmarks to the previous media hostname still require that old origin
or a separately managed redirect. Do not remove the old source while such URLs
or already-issued MinIO upload URLs remain in use.

## Copy and verify

`apps/api/scripts/migrate_r2.py` uses environment variables, never command-line
secrets. Provide `SOURCE_ENDPOINT`, `SOURCE_BUCKET_NAME`, `SOURCE_ACCESS_KEY_ID`,
`SOURCE_SECRET_ACCESS_KEY`, and the four R2 fields above through a private runtime
environment. Run from `apps/api` using its virtualenv:

    .venv/bin/python scripts/migrate_r2.py
    .venv/bin/python scripts/migrate_r2.py --copy

The default only inventories. `--copy` copies missing objects, preserves keys
and metadata, reads back SHA-256 plus size, refuses conflicting target content,
and checks the source inventory did not change during its pass. Existing target
objects are never intentionally overwritten; do not run concurrent target
writers for the same keys. This is not a distributed snapshot or a substitute
for pausing writers at final cutover. Source objects are never deleted.

Initial verified copy: 39 objects, 3,861,526 bytes. This is historical evidence,
not a promise that a later bucket has the same count. A private tar backup was
also made outside Git at `/home/thangbui/backups/inanh-r2/`.

## CI/CD and installed wrapper

Push to main runs deployment-wrapper/sync tests and backend pytest, then builds
immutable SHA-tagged images, synchronizes manifests and calls the root-owned
`/usr/local/sbin/deploy-inanh24h` on machine 108.

The installed wrapper is not updated by manifest synchronization. Install the
reviewed repository wrapper as root when its contract changes; preserve the old
wrapper first. The R2-aware wrapper applies only the selected component's
ConfigMap and Deployment, with the requested immutable image already inserted.
It deliberately does not apply ingress, placeholder secrets or the other
component's deployment. No privileged runner permissions are broadened.

Before switching, preserve deployment/configuration snapshots with mode 0600
under `/root/inanh-r2-rollback/` on 108. The R2 secret must exist before rollout.
Verify API health, actual R2 read/write, public media byte equality and the
rendered website after rollout. Reconcile source again to include late uploads.
Keep MinIO data intact during the rollback/old-client window.

Rolling back after new R2 writes requires preserving/copying those new objects
back first; restoring an old image/config alone can hide new uploads. There is
no automatic rollback claiming to solve that data-reconciliation problem.

## Retiring MinIO

Compose no longer starts a MinIO service (development defaults to local files;
production requires R2). Production ConfigMaps no longer reference MinIO.
The shared MinIO instance on LXC 105 hosts other applications: never stop it,
delete its other buckets or remove its data directory for this migration.
Retain `inanh24h-media` as a source backup until old clients/links are reconciled
and deletion is explicitly approved after final verification.
