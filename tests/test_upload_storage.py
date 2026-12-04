"""Deleting an uploaded file from the versioned documents bucket."""

from app.services import upload_storage


class _FakeS3:
    """list_object_versions + delete_objects, enough for delete_upload."""

    def __init__(self, entries):
        self.entries = entries
        self.deleted = []

    def get_paginator(self, name):
        assert name == "list_object_versions"
        fake = self

        class _Paginator:
            def paginate(self, Bucket, Prefix):
                versions = [e for e in fake.entries if e["Key"].startswith(Prefix) and not e.get("marker")]
                markers = [e for e in fake.entries if e["Key"].startswith(Prefix) and e.get("marker")]
                yield {"Versions": versions, "DeleteMarkers": markers}

        return _Paginator()

    def delete_objects(self, Bucket, Delete):
        self.deleted.extend(Delete["Objects"])


def test_every_version_and_marker_of_exactly_that_key_is_deleted(monkeypatch):
    key = "uploads/u/abc-report.pdf"
    s3 = _FakeS3(
        [
            {"Key": key, "VersionId": "v1"},
            {"Key": key, "VersionId": "v2"},
            {"Key": key, "VersionId": "m1", "marker": True},
            # Shares the prefix but is a different file: must survive.
            {"Key": key + ".bak", "VersionId": "other"},
        ]
    )
    monkeypatch.setattr(upload_storage.boto3, "client", lambda *_, **__: s3)

    assert upload_storage.delete_upload("bucket", key, "ap-south-1") == 3
    assert {o["VersionId"] for o in s3.deleted} == {"v1", "v2", "m1"}
    assert all(o["Key"] == key for o in s3.deleted)


def test_new_uploads_go_under_the_uploads_prefix():
    key = upload_storage.upload_key("user-1", "upload-2", "Treatment History.pdf")
    assert key == "uploads/user-1/upload-2-Treatment History.pdf"
    assert key.startswith(upload_storage.UPLOADS_PREFIX)
