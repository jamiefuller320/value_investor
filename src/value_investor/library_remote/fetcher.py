"""Pluggable cold-object fetch (mockable; no AWS in unit tests)."""

from __future__ import annotations

import hashlib
from typing import Protocol
from urllib.parse import urlparse


class LibraryColdFetcher(Protocol):
    """Fetch bytes for a manifest ``s3_key`` under ``bucket_prefix``."""

    def fetch_object(
        self,
        *,
        bucket_prefix: str,
        s3_key: str,
        expected_sha256: str,
        expected_bytes: int,
    ) -> bytes: ...


class InMemoryColdFetcher:
    """Test double keyed by ``s3_key`` (and optional full ``s3://`` URI)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, s3_key: str, payload: bytes, *, bucket_prefix: str = "") -> None:
        self.objects[s3_key] = payload
        if bucket_prefix:
            parsed = urlparse(bucket_prefix.rstrip("/"))
            bucket = parsed.netloc
            base = (parsed.path or "/").lstrip("/")
            full_key = f"{base}/{s3_key}".replace("//", "/") if base else s3_key
            self.objects[f"s3://{bucket}/{full_key}"] = payload

    def fetch_object(
        self,
        *,
        bucket_prefix: str,
        s3_key: str,
        expected_sha256: str,
        expected_bytes: int,
    ) -> bytes:
        parsed = urlparse(bucket_prefix.rstrip("/") + "/")
        bucket = parsed.netloc
        base = (parsed.path or "/").lstrip("/")
        full_key = f"{base}/{s3_key}".replace("//", "/") if base else s3_key
        uri = f"s3://{bucket}/{full_key}"
        payload = self.objects.get(s3_key)
        if payload is None:
            payload = self.objects.get(uri)
        if payload is None:
            raise KeyError(s3_key)
        digest = hashlib.sha256(payload).hexdigest()
        if digest != str(expected_sha256).lower():
            raise ValueError(f"sha256 mismatch for {s3_key}")
        if int(expected_bytes) != len(payload):
            raise ValueError(f"bytes mismatch for {s3_key}")
        return payload


class Boto3ColdFetcher:
    """Production fetcher (lazy boto3 import)."""

    def fetch_object(
        self,
        *,
        bucket_prefix: str,
        s3_key: str,
        expected_sha256: str,
        expected_bytes: int,
    ) -> bytes:
        import boto3

        parsed = urlparse(bucket_prefix.rstrip("/") + "/")
        bucket = parsed.netloc
        base = (parsed.path or "/").lstrip("/")
        key = f"{base}/{s3_key}".replace("//", "/") if base else s3_key
        client = boto3.client("s3")
        response = client.get_object(Bucket=bucket, Key=key)
        payload = response["Body"].read()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != str(expected_sha256).lower():
            raise ValueError(f"S3 object sha256 mismatch for {key}")
        if int(expected_bytes) != len(payload):
            raise ValueError(f"S3 object size mismatch for {key}")
        return payload
