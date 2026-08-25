from __future__ import annotations

import io
from pathlib import Path

import boto3
from botocore.config import Config
from loguru import logger

from app.config import settings


class S3Storage:
    def __init__(self) -> None:
        self._client = self._make_client(settings.s3_endpoint_url)
        public_endpoint = settings.s3_public_endpoint_url or settings.s3_endpoint_url
        self._public_client = (
            self._client
            if public_endpoint == settings.s3_endpoint_url
            else self._make_client(public_endpoint)
        )
        self._buckets = [settings.s3_bucket_raw, settings.s3_bucket_renders]

    @staticmethod
    def _make_client(endpoint: str):
        return boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
            config=Config(signature_version="s3v4"),
        )

    def ensure_buckets(self) -> None:
        existing = {b["Name"] for b in self._client.list_buckets().get("Buckets", [])}
        for bucket in self._buckets:
            if bucket not in existing:
                self._client.create_bucket(Bucket=bucket)
                logger.info("Created S3 bucket: {}", bucket)

    def put(self, bucket: str, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self._client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=content_type)
        logger.debug("S3 put {}/{} ({} bytes)", bucket, key, len(data))

    def put_file(self, bucket: str, key: str, path: Path, content_type: str = "application/octet-stream") -> None:
        """Заливка с диска без подъёма файла в память.

        upload_file сам режет большие объекты на multipart-части — двухгигабайтное
        видео исходника через put() в оперативке контейнера не поместилось бы.
        """
        self._client.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": content_type})
        logger.debug("S3 put-file {}/{} ← {}", bucket, key, path)

    def get(self, bucket: str, key: str) -> bytes:
        response = self._client.get_object(Bucket=bucket, Key=key)
        return response["Body"].read()

    def delete(self, bucket: str, key: str) -> None:
        self._client.delete_object(Bucket=bucket, Key=key)
        logger.debug("S3 deleted {}/{}", bucket, key)

    def presign_get(self, bucket: str, key: str, ttl: int = 3600) -> str:
        url = self._public_client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=ttl,
        )
        return url

    def download_to_file(self, bucket: str, key: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(bucket, key, str(dest))
        logger.debug("S3 downloaded {}/{} → {}", bucket, key, dest)


storage = S3Storage()
