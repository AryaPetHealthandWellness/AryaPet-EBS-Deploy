"""Uploaded documents in S3 are only a hand-off to the extraction worker.

The app keeps each original on the phone and never downloads one back (see the app's
ReportFileStore), so the worker deletes each file as soon as it has read it
(app/workers/processing_consumer.py), and deleting a document deletes its file too.
"""

import boto3

# Presigned upload keys start with this, so the worker can tell users' uploads apart
# from anything else in the bucket (e.g. reference/venom/) and only ever deletes those.
UPLOADS_PREFIX = "uploads/"


def upload_key(user_id: object, upload_id: object, filename: str) -> str:
    return f"{UPLOADS_PREFIX}{user_id}/{upload_id}-{filename}"


def delete_upload(bucket: str, key: str, region: str) -> int:
    """Permanently deletes an uploaded file and returns how many versions went.

    The bucket is versioned, so a plain delete would only hide the file behind a
    delete marker and keep its bytes. This removes every version and marker of
    exactly this key instead."""
    s3 = boto3.client("s3", region_name=region)
    versions = []
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket, Prefix=key):
        for entry in page.get("Versions", []) + page.get("DeleteMarkers", []):
            # Prefix matching would also catch "report.pdf.bak"; only this key goes.
            if entry["Key"] == key:
                versions.append({"Key": key, "VersionId": entry["VersionId"]})
    for start in range(0, len(versions), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": versions[start : start + 1000], "Quiet": True})
    return len(versions)
