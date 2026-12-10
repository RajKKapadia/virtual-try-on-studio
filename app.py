"""Local virtual try-on demo using The New Black AI's v1 REST API."""
import os
import re
import asyncio
import logging
from pathlib import Path
from typing import Literal
from io import BytesIO

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError

load_dotenv(Path(__file__).with_name('.env'))
BASE = 'https://thenewblack.ai/api/v1'
ROOT = Path(__file__).parent
MAX_FILE = 15 * 1024 * 1024
# Leave room for multipart headers below a 1 MB request-body limit.
MAX_RETRY_FILE = 900_000
MAX_RESULT = 40 * 1024 * 1024
MIME = {'JPEG': 'image/jpeg', 'PNG': 'image/png', 'WEBP': 'image/webp'}
EXT = {'image/jpeg': 'jpg', 'image/png': 'png', 'image/webp': 'webp'}
app = FastAPI(title='Virtual Try-On Studio', docs_url='/docs', redoc_url=None)
app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')
# Local, single-user demo: no persistence or public account/session isolation.
jobs: dict[str, dict] = {}
log = logging.getLogger(__name__)


def api_key() -> str:
    key = os.getenv('TNB_API_KEY', '').strip()
    if not key or key == 'your_api_key_here':
        raise HTTPException(503, 'Set TNB_API_KEY in .env, then restart the server.')
    return key


def api_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=BASE + '/', headers={'Authorization': f'Bearer {api_key()}'}, timeout=httpx.Timeout(60, connect=15))


async def request_json(client, method, path, **kwargs):
    try:
        res = await client.request(method, path, **kwargs)
    except httpx.RequestError as exc:
        log.warning('Provider request failed: %s', type(exc).__name__)
        raise HTTPException(502, 'Could not reach The New Black AI. Check your connection and try again.') from exc
    if not res.is_success:
        messages = {400: 'The provider rejected the request. Check the inputs.', 401: 'API key was rejected. Check your .env file.', 402: 'Insufficient generation credits.', 403: 'Your API key or plan does not permit this action.', 413: 'The provider rejected the image size.', 422: 'The provider rejected the image or generation parameters.', 429: 'Provider rate limit reached. Please try again shortly.'}
        log.warning('Provider status %s on %s', res.status_code, path)
        raise HTTPException(res.status_code if res.status_code in messages else 502, messages.get(res.status_code, 'The New Black AI returned an unexpected error.'))
    try:
        body = res.json()
        if not isinstance(body, dict): raise ValueError('Expected object')
        return body
    except ValueError as exc:
        raise HTTPException(502, 'The provider returned an invalid response.') from exc


async def validate_image(file: UploadFile):
    data = await file.read(MAX_FILE + 1)
    await file.close()
    if not data or len(data) > MAX_FILE:
        raise HTTPException(400, 'Each image must be non-empty and no larger than 15 MB.')
    try:
        with Image.open(BytesIO(data)) as image:
            mime = MIME.get(image.format)
            if not mime or image.width * image.height > 40_000_000:
                raise ValueError('Unsupported image')
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, 'Upload a valid JPG, PNG or WebP image (up to 40 megapixels).') from exc
    return (f'input.{EXT[mime]}', data, mime)


def compact_image(data: bytes) -> tuple[str, bytes, str] | None:
    with Image.open(BytesIO(data)) as source:
        ImageOps.exif_transpose(source, in_place=True)
        mode = 'RGBA' if source.has_transparency_data else 'RGB'
        with source.convert(mode) as image:
            for side in (2048, 1536, 1024, 768):
                image.thumbnail((side, side), Image.Resampling.LANCZOS)
                with BytesIO() as buffer:
                    image.save(buffer, 'WEBP', quality=85, icc_profile=source.info.get('icc_profile') or b'')
                    if buffer.tell() <= MAX_RETRY_FILE and buffer.tell() < len(data):
                        return ('input.webp', buffer.getvalue(), 'image/webp')
    return None


async def upload(client, image, label):
    try:
        result = await request_json(client, 'POST', 'media/upload', files={'file': image})
    except HTTPException as exc:
        if exc.status_code != 413:
            raise
        log.info('Preparing a smaller %s after upload rejection (%s bytes)', label, len(image[1]))
        try:
            smaller = await asyncio.to_thread(compact_image, image[1])
        except (OSError, ValueError) as prepare_error:
            log.warning('Could not compress %s: %s', label, type(prepare_error).__name__)
            smaller = None
        size_error = f'The New Black AI rejected the {label} because of its size. Choose a smaller version of that photo and try again.'
        if smaller is None:
            raise HTTPException(413, size_error) from exc
        try:
            result = await request_json(client, 'POST', 'media/upload', files={'file': smaller})
        except HTTPException as retry_error:
            if retry_error.status_code == 413:
                raise HTTPException(413, size_error) from retry_error
            raise
    url = result.get('url')
    if not isinstance(url, str) or not url.startswith('https://'):
        raise HTTPException(502, 'Provider upload response did not contain an HTTPS image URL.')
    return url


@app.get('/')
async def index():
    return FileResponse(ROOT / 'static/index.html')


@app.get('/api/credits')
async def credits():
    async with api_client() as client:
        body = await request_json(client, 'GET', 'credits')
    return {'credits': body.get('credits')}


@app.post('/api/try-on', status_code=202)
async def try_on(person: UploadFile = File(...), garments: list[UploadFile] = File(...), tier: Literal['standard', 'pro', 'ultra'] = Form('standard')):
    if not 1 <= len(garments) <= 3:
        raise HTTPException(400, 'Choose between one and three garment photos.')
    images = await asyncio.gather(*(validate_image(f) for f in [person, *garments]))
    labels = ['person photo', *(f'garment photo {i}' for i in range(1, len(garments) + 1))]
    async with api_client() as client:
        # Let sibling uploads finish before the shared client closes on an error.
        uploads = await asyncio.gather(
            *(upload(client, image, label) for image, label in zip(images, labels)),
            return_exceptions=True,
        )
        urls = []
        for uploaded in uploads:
            if isinstance(uploaded, BaseException):
                raise uploaded
            urls.append(uploaded)
        body = await request_json(client, 'POST', 'generate', json={
            'workflow': 'virtual_try_on-v1', 'model_image': urls[0],
            'product_images': urls[1:], 'tier': tier, 'ratio': 'auto',
        })
    job_id = body.get('generation_id')
    if not isinstance(job_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', job_id):
        raise HTTPException(502, 'The provider did not return a valid generation ID.')
    jobs[job_id] = {'status': 'running'}
    return {'generation_id': job_id, 'status': body.get('status', 'running')}


@app.get('/api/try-on/{job_id}')
async def status(job_id: str):
    if job_id not in jobs: raise HTTPException(404, 'Unknown generation. Start a new try-on.')
    async with api_client() as client:
        body = await request_json(client, 'GET', f'generations/{job_id}')
    state = body.get('status', 'running')
    if state == 'succeeded':
        result = body.get('result') or {}
        url = result.get('url')
        if not isinstance(url, str) or not url.startswith('https://'):
            raise HTTPException(502, 'Generation succeeded but no image URL was returned.')
        jobs[job_id].update(status=state, url=url)
        return {'status': state, 'image_url': f'/api/try-on/{job_id}/image'}
    jobs[job_id]['status'] = state
    return {'status': state}


@app.get('/api/try-on/{job_id}/image')
async def result_image(job_id: str, download: bool = False):
    job = jobs.get(job_id, {})
    if job.get('status') != 'succeeded' or not job.get('url'):
        raise HTTPException(404, 'The result is not available yet.')
    # Only fetch a provider-returned URL; no arbitrary URL from the browser, no API key sent to CDN.
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            async with client.stream('GET', job['url']) as res:
                if not res.is_success: raise HTTPException(502, 'Could not retrieve the result image.')
                mime = res.headers.get('content-type', '').split(';')[0].strip().lower()
                if mime not in EXT: raise HTTPException(502, 'Unexpected result image format.')
                data = bytearray()
                async for chunk in res.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX_RESULT: raise HTTPException(502, 'Result image exceeds the download limit.')
    except httpx.RequestError as exc:
        raise HTTPException(502, 'Could not download the result from the provider.') from exc
    headers = {'Cache-Control': 'private, no-store'}
    if download: headers['Content-Disposition'] = f'attachment; filename="virtual-try-on.{EXT[mime]}"'
    return Response(bytes(data), media_type=mime, headers=headers)
