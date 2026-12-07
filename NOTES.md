# Architecture & Operations Notes

## F-030: MinIO Licensing Review (AGPLv3) vs S3-Compatible Alternatives

- **Current State:** `docker-compose.yml` uses `minio/minio:RELEASE.2025-02-18T16-25-55Z` over the MinIO S3-compatible HTTP API via the `minio` Python SDK (`src/main.py` and `src/ingestion/pipeline.py`).
- **Licensing Risk:** MinIO is licensed under **GNU AGPLv3**. While running MinIO as a separate object-storage service over HTTP/S3 does not automatically re-license `AskTheCompany` if no MinIO code is linked, many enterprise legal/compliance teams restrict AGPLv3 software inside commercial/hosted deployments unless a MinIO Enterprise commercial license is procured.
- **Recommended Pilot/Production Options:**
  1. **Air-Gapped On-Premises:** Replace MinIO with an **Apache-2.0** S3-compatible object store (such as **SeaweedFS** S3 gateway or **Ceph RGW**) or obtain a commercial MinIO license before customer rollout.
  2. **Cloud Deployments:** Point `MINIO_ENDPOINT`, `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, and `MINIO_SECURE=true` (or migrate the thin client wrapper to `boto3`) at managed **AWS S3**, **GCS S3-compat**, or **Azure Blob S3 gateway**.
- **Rule 8 Note:** Storage backend migration is isolated behind S3 coordinates (`minio://documents/...`) and deferred pending infrastructure sign-off.
