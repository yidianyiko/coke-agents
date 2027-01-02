# -*- coding: utf-8 -*-
import logging
import os
from itertools import islice
from typing import Optional

import oss2
from oss2.credentials import EnvironmentVariableCredentialsProvider

logging.basicConfig(level=logging.INFO, format="%(asctime)s-%(levelname)s-%(message)s")

endpoint = os.getenv("OSS_ENDPOINT", "https://oss-cn-shanghai.aliyuncs.com")
region = os.getenv("OSS_REGION", "cn-shanghai")

bucket_name = os.getenv("OSS_BUCKET_NAME", "coke-20251114")
_bucket: Optional[oss2.Bucket] = None


def _missing_credential_vars() -> list[str]:
    return [
        var
        for var in ("OSS_ACCESS_KEY_ID", "OSS_ACCESS_KEY_SECRET")
        if not os.getenv(var)
    ]


_startup_missing = _missing_credential_vars()
if _startup_missing:
    logging.warning(
        "OSS media operations are disabled at startup; missing environment "
        "variables: %s",
        ", ".join(_startup_missing),
    )


def _get_bucket() -> oss2.Bucket:
    global _bucket
    if _bucket is not None:
        return _bucket

    missing = _missing_credential_vars()
    if missing:
        raise RuntimeError(
            "OSS media operations are unavailable; missing environment "
            f"variables: {', '.join(missing)}"
        )

    auth = oss2.ProviderAuthV4(EnvironmentVariableCredentialsProvider())
    _bucket = oss2.Bucket(auth, endpoint, bucket_name, region=region)
    return _bucket


class _LazyBucket:
    def __getattr__(self, name):
        return getattr(_get_bucket(), name)

    def __repr__(self):
        state = "initialized" if _bucket is not None else "not initialized"
        return f"<_LazyBucket {state}>"


bucket = _LazyBucket()


def create_bucket(bucket):
    try:
        bucket.create_bucket(oss2.models.BUCKET_ACL_PRIVATE)
        logging.info("Bucket created successfully")
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to create bucket: {e}")


def upload_file(bucket, object_name, data):
    try:
        result = bucket.put_object(object_name, data)
        logging.info(f"File uploaded successfully, status code: {result.status}")
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to upload file: {e}")


def download_file(bucket, object_name):
    try:
        file_obj = bucket.get_object(object_name)
        content = file_obj.read().decode("utf-8")
        logging.info("File content:")
        logging.info(content)
        return content
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to download file: {e}")


def list_objects(bucket):
    try:
        objects = list(islice(oss2.ObjectIterator(bucket), 10))
        for obj in objects:
            logging.info(obj.key)
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to list objects: {e}")


def delete_objects(bucket):
    try:
        objects = list(islice(oss2.ObjectIterator(bucket), 100))
        if objects:
            for obj in objects:
                bucket.delete_object(obj.key)
                logging.info(f"Deleted object: {obj.key}")
        else:
            logging.info("No objects to delete")
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to delete objects: {e}")


def delete_bucket(bucket):
    try:
        bucket.delete_bucket()
        logging.info("Bucket deleted successfully")
    except oss2.exceptions.OssError as e:
        logging.error(f"Failed to delete bucket: {e}")


if __name__ == "__main__":

    url = bucket.sign_url("GET", "test.silk", 5 * 60)
    print(url)
