#!/usr/bin/env python3
"""Package RetroVault and upload RetroVault_multiplataforma.zip to Google Cloud Storage (S3 HMAC API)."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import os
import sys
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.package_release import build_release_zip


def _load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip().strip('"').strip("'")
        values[key.strip()] = val
    return values


def _sign_hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_headers(
    *,
    method: str,
    endpoint: str,
    bucket: str,
    object_key: str,
    region: str,
    access_key: str,
    secret_key: str,
    payload: bytes,
    content_type: str,
    cache_control: str = "no-cache",
    acl: str | None = "public-read",
    user_agent: str = "RetroVault-Publisher/1.0",
) -> tuple[str, dict[str, str]]:
    parsed = urlparse(endpoint.rstrip("/"))
    host = parsed.netloc
    encoded_key = "/".join(quote(part, safe="-_.~") for part in object_key.lstrip("/").split("/"))
    canonical_uri = f"/{quote(bucket, safe='-_.~')}/{encoded_key}"
    url = f"{parsed.scheme}://{host}{canonical_uri}"

    now = dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload).hexdigest()

    headers_to_sign: dict[str, str] = {
        "cache-control": cache_control,
        "content-type": content_type,
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if acl:
        headers_to_sign["x-amz-acl"] = acl

    sorted_keys = sorted(headers_to_sign.keys())
    canonical_headers = "".join(f"{k}:{headers_to_sign[k]}\n" for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)

    canonical_request = "\n".join(
        [
            method,
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )

    credential_scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _sign_hmac(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _sign_hmac(k_date, region)
    k_service = _sign_hmac(k_region, "s3")
    k_signing = _sign_hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    req_headers = {
        "Authorization": auth_header,
        "Cache-Control": cache_control,
        "Content-Type": content_type,
        "User-Agent": user_agent,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if acl:
        req_headers["x-amz-acl"] = acl
    return url, req_headers


def upload_file_to_gcs(
    *,
    local_file: Path,
    bucket: str,
    object_key: str,
    endpoint: str,
    region: str,
    access_key: str,
    secret_key: str,
    public: bool = True,
    content_type: str = "application/zip",
    user_agent: str = "RetroVault-Publisher/1.0",
) -> str:
    payload = local_file.read_bytes()
    acl: str | None = "public-read" if public else None

    with httpx.Client(timeout=60.0) as client:
        url, headers = _sigv4_headers(
            method="PUT",
            endpoint=endpoint,
            bucket=bucket,
            object_key=object_key,
            region=region,
            access_key=access_key,
            secret_key=secret_key,
            payload=payload,
            content_type=content_type,
            acl=acl,
            user_agent=user_agent,
        )
        resp = client.put(url, content=payload, headers=headers)
        if (
            resp.status_code == 400
            and acl is not None
            and "uniform bucket-level access" in resp.text.lower()
        ):
            # Bucket uses Uniform Bucket-Level Access (IAM-managed public access); retry without legacy ACL header
            url, headers = _sigv4_headers(
                method="PUT",
                endpoint=endpoint,
                bucket=bucket,
                object_key=object_key,
                region=region,
                access_key=access_key,
                secret_key=secret_key,
                payload=payload,
                content_type=content_type,
                acl=None,
                user_agent=user_agent,
            )
            resp = client.put(url, content=payload, headers=headers)

        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(
                f"Error subiendo a GCS (HTTP {resp.status_code}): {resp.text[:400]}"
            )
    return url


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Empaqueta RetroVault y sube el ZIP al bucket de Google Cloud Storage."
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=None,
        help="Ruta a archivo .env con credenciales HMAC de GCS (o usa variable GCP_ENV_FILE).",
    )
    parser.add_argument(
        "--bucket",
        default="",
        help="Nombre del bucket GCS (por defecto toma S3_BUCKET_NAME del entorno/.env).",
    )
    parser.add_argument(
        "--key",
        default="retrovault/RetroVault_multiplataforma.zip",
        help="Ruta destino dentro del bucket.",
    )
    parser.add_argument(
        "--private",
        action="store_true",
        help="Subir sin ACL public-read.",
    )
    parser.add_argument(
        "--no-rebuild",
        action="store_true",
        help="No regenerar dist/RetroVault_multiplataforma.zip antes de subir.",
    )
    args = parser.parse_args()

    env_file = args.env_file
    if env_file is None and os.environ.get("GCP_ENV_FILE"):
        env_file = Path(os.environ["GCP_ENV_FILE"])

    file_env = _load_env_file(env_file) if env_file else {}

    def _get(name: str, alt: str = "", default: str = "") -> str:
        for cand in (name, alt):
            if not cand:
                continue
            if os.environ.get(cand):
                return os.environ[cand].strip()
            if file_env.get(cand):
                return file_env[cand].strip()
        return default

    access_key = _get("AWS_ACCESS_KEY_ID", "aws_access_key_id")
    secret_key = _get("AWS_SECRET_ACCESS_KEY", "aws_secret_access_key")
    bucket = args.bucket.strip() or _get("S3_BUCKET_NAME")
    region = _get("AWS_REGION", default="us-central1")
    endpoint = _get("S3_ENDPOINT", default="https://storage.googleapis.com")

    if not access_key or not secret_key or not bucket:
        print(
            "Error: faltan credenciales HMAC (aws_access_key_id / aws_secret_access_key) "
            "o S3_BUCKET_NAME. Pasa --env-file o define las variables de entorno.",
            file=sys.stderr,
        )
        return 1

    zip_path = PROJECT_ROOT / "dist" / "RetroVault_multiplataforma.zip"
    if not args.no_rebuild or not zip_path.is_file():
        count, size = build_release_zip(PROJECT_ROOT, zip_path)
        print(f"ZIP empaquetado: {zip_path} ({count} archivos, {size / 1024:.1f} KB)")

    extra_ua = os.environ.get("RETROVAULT_PUBLISH_UA_EXTRA", "").strip()
    ua = f"RetroVault-Publisher/1.0 {extra_ua}".strip()

    public_url = upload_file_to_gcs(
        local_file=zip_path,
        bucket=bucket,
        object_key=args.key,
        endpoint=endpoint,
        region=region,
        access_key=access_key,
        secret_key=secret_key,
        public=not args.private,
        user_agent=ua,
    )
    print(f"Subida completada: {public_url}")

    # Verify public accessibility via HEAD
    try:
        with httpx.Client(timeout=15.0) as client:
            head = client.head(public_url, headers={"User-Agent": ua})
            clen = head.headers.get("content-length", "?")
            print(f"Verificación pública HEAD: HTTP {head.status_code} ({clen} bytes)")
    except Exception as exc:
        print(f"Aviso: no se pudo verificar HEAD público ({exc})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
