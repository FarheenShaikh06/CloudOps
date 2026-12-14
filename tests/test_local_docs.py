import re
from fastapi.testclient import TestClient
from cloudops.manager.service import app


def test_swagger_has_local_assets_and_no_external_validator():
    # Without lifespan this checks HTML generation without starting controllers.
    client=TestClient(app)
    reply=client.get('/docs')
    assert reply.status_code==200
    assert not re.search(r'(?:src|href)="https?://',reply.text)
    assert '/docs-assets/swagger-ui-bundle.js' in reply.text
    assert '"validatorUrl": null' in reply.text
    assert '"persistAuthorization": false' in reply.text
    assert client.get('/redoc',follow_redirects=False).headers['location']=='/docs'
