import os
import urllib.parse

import boto3
from botocore.config import Config


class S3:
    """The existing production S3 publisher, with finite network timeouts."""
    def __init__(self):
        self.client = boto3.Session().client(
            "s3", config=Config(connect_timeout=5, read_timeout=15,
                                retries={"max_attempts": 2}))

    def upload(self, file, date):
        extension = os.path.basename(file).rsplit(".", 1)[1]
        file_name = "{}.{}".format(date, extension)
        self.client.upload_file(
            file, "oo-prod-mailbot", file_name,
            ExtraArgs={"ContentType": "image/jpeg", "ACL": "public-read"})
        return "https://oo-prod-mailbot.s3.us-west-1.amazonaws.com/{}".format(
            urllib.parse.quote(file_name, safe=""))
