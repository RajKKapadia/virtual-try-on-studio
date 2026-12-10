from email import policy
from email.parser import BytesParser
from io import BytesIO

import httpx
import pytest
from PIL import Image
from fastapi.testclient import TestClient
import app as module


def png():
    b=BytesIO(); Image.new('RGB',(16,16),'red').save(b,'PNG'); return b.getvalue()


def test_workflow(monkeypatch):
    calls=[]
    def handler(req):
        import json
        calls.append((req.method,req.url.path))
        if req.url.path.endswith('/media/upload'):
            assert 'multipart/form-data' in req.headers['content-type']
            assert b'name="file"' in req.content
            return httpx.Response(200,json={'url':f'https://cloud.thenewblack.ai/input-{len(calls)}.png'})
        if req.url.path.endswith('/generate'):
            body=json.loads(req.content)
            assert body['workflow']=='virtual_try_on-v1'
            assert body['model_image'].startswith('https://')
            assert len(body['product_images'])==1
            assert body['tier']=='pro' and body['ratio']=='auto'
            return httpx.Response(202,json={'generation_id':'demo-id','status':'running'})
        if req.url.path.endswith('/generations/demo-id'):
            n=sum(1 for _, p in calls if p.endswith('/generations/demo-id'))
            return httpx.Response(200,json={'status':'running'} if n==1 else {'status':'succeeded','result':{'url':'https://cloud.thenewblack.ai/result.png'}})
        if req.url.path.endswith('/credits'): return httpx.Response(200,json={'credits':10})
        if req.url.path.endswith('/result.png'): return httpx.Response(200,content=png(),headers={'content-type':'image/png'})
        return httpx.Response(404)
    original=httpx.AsyncClient
    def mocked(*args,**kwargs): return original(*args,**kwargs,transport=httpx.MockTransport(handler))
    monkeypatch.setattr(module.httpx,'AsyncClient',mocked)
    monkeypatch.setenv('TNB_API_KEY','tnb_live_test')
    module.jobs.clear()
    client=TestClient(module.app)
    assert client.get('/').status_code==200
    assert client.get('/api/credits').json()=={'credits':10}
    response=client.post('/api/try-on',files=[('person',('p.png',png(),'image/png')),('garments',('g.png',png(),'image/png'))],data={'tier':'pro'})
    assert response.status_code==202,response.text
    assert client.get('/api/try-on/demo-id').json()['status']=='running'
    result=client.get('/api/try-on/demo-id').json()
    assert result['status']=='succeeded'
    download=client.get(result['image_url']+'?download=true')
    assert download.status_code==200 and download.content==png()
    assert 'attachment' in download.headers['content-disposition']
    assert client.get('/api/try-on/unknown').status_code==404


def test_invalid_file():
    client=TestClient(module.app)
    response=client.post('/api/try-on',files=[('person',('p.png',b'not an image','image/png')),('garments',('g.png',png(),'image/png'))])
    assert response.status_code==400


@pytest.mark.parametrize('reject_retry', [False, True])
def test_oversized_upload_retries_with_smaller_image(monkeypatch, reject_retry):
    with Image.effect_noise((2400, 1600), 90).convert('RGBA') as garment:
        garment.putalpha(128)
        exif = garment.getexif()
        exif[274] = 6  # Rotate the source to portrait orientation when displayed.
        with BytesIO() as buffer:
            garment.save(buffer, 'PNG', exif=exif)
            large_png = buffer.getvalue()
    assert module.MAX_RETRY_FILE < len(large_png) <= module.MAX_FILE

    uploads = []
    generations = []

    def handler(request):
        if request.url.path.endswith('/media/upload'):
            content_type = request.headers['content-type'].encode('ascii')
            multipart = BytesParser(policy=policy.default).parsebytes(
                b'Content-Type: ' + content_type + b'\r\n\r\n' + request.content
            )
            part, = multipart.iter_parts()
            payload = part.get_payload(decode=True)
            uploads.append(payload)
            if payload == large_png:
                return httpx.Response(413)
            if payload == png():
                return httpx.Response(200, json={'url': 'https://example.com/person.png'})
            assert part.get_content_type() == 'image/webp'
            assert len(payload) <= module.MAX_RETRY_FILE
            with Image.open(BytesIO(payload)) as resized:
                assert resized.format == 'WEBP'
                assert resized.width < resized.height <= 2048
                assert resized.getpixel((0, 0))[3] == 128
            if reject_retry:
                return httpx.Response(413)
            return httpx.Response(200, json={'url': 'https://example.com/garment.webp'})
        assert request.url.path.endswith('/generate')
        generations.append(request)
        return httpx.Response(202, json={'generation_id': 'retry-demo'})

    monkeypatch.setattr(module, 'api_client', lambda: httpx.AsyncClient(
        base_url=module.BASE + '/', transport=httpx.MockTransport(handler)
    ))
    response = TestClient(module.app).post('/api/try-on', files=[
        ('person', ('person.png', png(), 'image/png')),
        ('garments', ('garment.png', large_png, 'image/png')),
    ])

    assert len(uploads) == 3
    assert uploads.count(large_png) == uploads.count(png()) == 1
    if reject_retry:
        assert response.status_code == 413
        assert 'garment photo 1' in response.json()['detail']
        assert not generations
    else:
        assert response.status_code == 202, response.text
        assert len(generations) == 1


def test_missing_key(monkeypatch):
    monkeypatch.delenv('TNB_API_KEY',raising=False)
    assert TestClient(module.app).get('/api/credits').status_code==503
