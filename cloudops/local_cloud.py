"""Fail-closed SDK transport for four explicitly local emulator services.

This is deliberately not a generic AWS client factory. No credential provider
chain, profile, proxy, external endpoint, redirect or real notification target
is permitted. Core Kubernetes modules do not depend on this optional layer.
"""
import os
import re
from urllib.parse import urlsplit

import boto3
import botocore.session
from botocore.config import Config

CLUSTER_ENDPOINT = "http://floci.cloudops-services.svc.cluster.local:4566"
HOST_ENDPOINT = "http://127.0.0.1:18666"
ENDPOINTS = {CLUSTER_ENDPOINT, HOST_ENDPOINT}
SERVICES = {"s3", "logs", "sns", "sqs"}
ACCOUNT = "000000000000"
REGION = "us-east-1"


class LocalCloud:
    def __init__(self, endpoint):
        if endpoint not in ENDPOINTS:
            raise ValueError("An exact explicitly configured CloudOps local endpoint is required")
        self.endpoint = endpoint
        self.clients = {}

    def check_url(self, url):
        base, actual = urlsplit(self.endpoint), urlsplit(url)
        if (actual.scheme, actual.netloc) != (base.scheme, base.netloc) or actual.username or actual.password or actual.fragment:
            raise ValueError("Non-local SDK request destination rejected")

    def queue_url(self, url):
        parsed = urlsplit(url)
        origin = parsed.scheme+"://"+parsed.netloc
        if origin not in ENDPOINTS or parsed.query or parsed.fragment or not re.fullmatch(r"/000000000000/cloudops-[a-zA-Z0-9_.-]+", parsed.path):
            raise ValueError("Invalid local queue URL")
        return self.endpoint+parsed.path

    def client(self, service):
        if service not in SERVICES:
            raise ValueError("Unsupported CloudOps emulator service")
        if service not in self.clients:
            session = botocore.session.Session()
            # Explicit instance settings override AWS_PROFILE/environment config.
            for key, value in {"profile": None, "config_file": os.devnull, "credentials_file": os.devnull,
                               "region": REGION, "metadata_service_timeout": 1}.items():
                session.get_component("config_store").set_config_variable(key, value)
            session.set_credentials("test", "test")
            client = boto3.Session(botocore_session=session).client(service, endpoint_url=self.endpoint,
                region_name=REGION, aws_access_key_id="test", aws_secret_access_key="test",
                config=Config(signature_version="s3v4" if service == "s3" else "v4",
                    connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 1}, proxies={},
                    ignore_configured_endpoint_urls=True, account_id_endpoint_mode="disabled",
                    request_checksum_calculation="when_required", response_checksum_validation="when_required",
                    s3={"addressing_style": "path"}))
            client.meta.events.register_first("before-send.*.*", lambda request, **kw: self.check_url(request.url))
            client.meta.events.register_first("needs-retry.*.*", self.reject_redirect)
            client.meta.events.register_first("before-parameter-build.*.*", self.check_parameters)
            self.clients[service] = client
        return self.clients[service]

    @staticmethod
    def reject_redirect(response=None, **kwargs):
        if response and 300 <= response[0].status_code < 400:
            raise ValueError("SDK redirects are disabled for the local emulator")

    def check_parameters(self, params, model, **kwargs):
        if "QueueUrl" in params:
            # Never silently accept/rewrite a public AWS QueueUrl.
            self.check_url(params["QueueUrl"])
            self.queue_url(params["QueueUrl"])
        if "Bucket" in params and not re.fullmatch(r"cloudops-[a-z0-9.-]+", params["Bucket"]):
            raise ValueError("Only CloudOps emulator buckets are allowed")
        if model.name == "Subscribe" and (params.get("Protocol") != "sqs" or not re.fullmatch(
                r"arn:aws:sqs:us-east-1:000000000000:cloudops-[a-zA-Z0-9_.-]+", params.get("Endpoint", ""))):
            raise ValueError("Only a local CloudOps SQS subscription is permitted")
        if "PhoneNumber" in params or "TargetArn" in params:
            raise ValueError("External notification targets are prohibited")
        for key, service in (("TopicArn", "sns"),):
            if key in params and not params[key].startswith(f"arn:aws:{service}:{REGION}:{ACCOUNT}:cloudops-"):
                raise ValueError("Non-local notification resource rejected")

    def close(self):
        for client in self.clients.values():
            client.close()
