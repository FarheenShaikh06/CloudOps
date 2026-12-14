"""Safety fixtures are synthetic transport tests, never live metric evidence."""
import pytest
from botocore.awsrequest import AWSResponse
from botocore.credentials import EnvProvider, InstanceMetadataProvider

from cloudops.local_cloud import LocalCloud, HOST_ENDPOINT, CLUSTER_ENDPOINT


@pytest.mark.parametrize("endpoint", [None, "", "https://s3.amazonaws.com", "http://169.254.169.254", "http://10.0.0.1:4566", HOST_ENDPOINT+"/", "http://test@127.0.0.1:18666"])
def test_endpoint_is_required_and_exact(endpoint):
    with pytest.raises(ValueError):
        LocalCloud(endpoint)


@pytest.mark.parametrize("service", ["s3", "logs", "sns", "sqs"])
def test_poisoned_environment_cannot_select_cloud_credentials_or_endpoint(monkeypatch, service):
    for key, value in {"AWS_PROFILE":"nonexistent-poison", "AWS_CONFIG_FILE":"nonexistent-config", "AWS_SHARED_CREDENTIALS_FILE":"nonexistent-credentials",
        "AWS_ACCESS_KEY_ID":"POISON", "AWS_SECRET_ACCESS_KEY":"POISON", "AWS_SESSION_TOKEN":"POISON", "AWS_ENDPOINT_URL":"https://aws.invalid",
        "AWS_EC2_METADATA_SERVICE_ENDPOINT":"http://169.254.169.254", "HTTPS_PROXY":"http://proxy.invalid:8080"}.items():
        monkeypatch.setenv(key,value)
    def forbidden(*args, **kwargs):
        raise AssertionError("Credential discovery was invoked")
    monkeypatch.setattr(EnvProvider,"load",forbidden)
    monkeypatch.setattr(InstanceMetadataProvider,"load",forbidden)
    cloud=LocalCloud(HOST_ENDPOINT)
    client=cloud.client(service)
    assert client.meta.endpoint_url == HOST_ENDPOINT
    assert client._request_signer._credentials.access_key == "test"
    assert client._request_signer._credentials.secret_key == "test"
    assert client._request_signer._credentials.token is None
    assert client.meta.config.proxies == {}
    assert client.meta.config.retries["total_max_attempts"] == 1
    cloud.close()


def test_redirect_stops_before_external_transport(monkeypatch):
    cloud=LocalCloud(HOST_ENDPOINT)
    client=cloud.client("s3")
    attempts=[]
    class Empty:
        def stream(self, **kwargs):
            yield b""
    def send(request):
        attempts.append(request.url)
        return AWSResponse(request.url,302,{"location":"https://s3.amazonaws.com/"},Empty())
    monkeypatch.setattr(client._endpoint.http_session,"send",send)
    with pytest.raises(ValueError,match="redirects"):
        client.list_buckets()
    assert attempts == [HOST_ENDPOINT+"/"]
    cloud.close()


def test_external_queue_and_notification_targets_fail_before_send(monkeypatch):
    cloud=LocalCloud(HOST_ENDPOINT)
    with pytest.raises(ValueError):
        cloud.queue_url("https://sqs.us-east-1.amazonaws.com/000000000000/cloudops-incidents")
    assert cloud.queue_url(CLUSTER_ENDPOINT+"/000000000000/cloudops-incidents") == HOST_ENDPOINT+"/000000000000/cloudops-incidents"
    for params in [{"Protocol":"https","Endpoint":"https://external.invalid/"}, {"Protocol":"sqs","Endpoint":"arn:aws:sqs:us-east-1:123456789012:cloudops-test"}]:
        with pytest.raises(ValueError):
            cloud.client("sns").subscribe(TopicArn="arn:aws:sns:us-east-1:000000000000:cloudops-test",**params)
    with pytest.raises(ValueError):
        cloud.client("sqs").send_message(QueueUrl="https://sqs.us-east-1.amazonaws.com/000000000000/cloudops-incidents",MessageBody="blocked")
    with pytest.raises(ValueError):
        cloud.client("sns").publish(PhoneNumber="+10000000000",Message="blocked")
    cloud.close()


def test_final_destination_validation_rejects_host_changes():
    cloud=LocalCloud(CLUSTER_ENDPOINT)
    for url in ["https://s3.amazonaws.com/", "http://169.254.169.254/latest/", "http://floci.cloudops-services.svc.cluster.local.evil:4566/", "http://floci.cloudops-services.svc.cluster.local:80/"]:
        with pytest.raises(ValueError):
            cloud.check_url(url)
