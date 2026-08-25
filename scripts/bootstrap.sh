#!/usr/bin/env bash
set -euo pipefail

echo "==> Applying Alembic migrations…"
alembic upgrade head

echo "==> Creating S3 buckets via Python…"
python - <<'EOF'
from app.storage.s3 import storage
storage.ensure_buckets()
print("Buckets ready.")
EOF

echo "==> Bootstrap complete."
