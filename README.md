# Virtual Try-On Studio

A small local-first, end-to-end demo for The New Black AI's virtual try-on REST API. FastAPI backend, vanilla HTML/CSS/JavaScript frontend. No Node.js build, database, external storage account, or tunnel needed.

## Run locally (Linux / macOS)

Requires Python 3.10+ and a valid v1 The New Black AI API key with **generate** and **read** scopes.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Edit `.env` and replace the placeholder with your own key. Never commit or show this file in a recording. If you have a legacy key, create a v1 key in the API/MCP/CLI section of your The New Black AI account.

```bash
uvicorn app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Upload a clear personal photo and one to three garment photos, select quality, acknowledge permission and generate. The result can be compared and downloaded. The credit balance is displayed when available. `/docs` exposes the local FastAPI schema.

## Request flow

1. Browser sends multipart files to `POST /api/try-on`.
2. Backend checks file content and uploads each file via `POST https://thenewblack.ai/api/v1/media/upload` (multipart `file`). If the provider rejects a file with HTTP 413, the backend prepares a smaller WebP copy and retries that upload once when possible.
3. Backend calls `POST /api/v1/generate` on The New Black AI with the returned HTTPS URLs as `model_image` and `product_images`, `workflow: virtual_try_on-v1`, `tier`, and `ratio: auto`.
4. Browser polls the local `GET /api/try-on/{id}`; backend polls `GET /api/v1/generations/{id}` every ~3 seconds while the browser is open.
5. Once successful, the backend proxies the provider's image through the local `/api/try-on/{id}/image` route for display and download. No API key appears in browser requests.

API docs: https://thenewblack.ai/clothing_fashion_api_integrations/virtual-try-on and https://thenewblack.ai/clothing_fashion_api_integrations

Quality options: standard (1K / 1 credit), pro (2K / 3 credits), ultra (4K / 7 credits, plan restrictions apply). The result URL is documented to expire after 48 hours; download immediately if keeping it. Generation charges, plan restrictions, and output fidelity are determined by the provider. The demo is not a sizing or fit prediction tool.

## Recording tips

Use a front-facing, well-lit image with the relevant body area visible, and a clear product photo showing the whole garment. Start with Fast to verify the workflow; compare Pro afterward. Record the UI, API request flow and the final before/after comparison. Avoid displaying `.env` or authorization headers.

## Tests

```bash
pip install pytest
python -m pytest -q
```

The tests mock upstream HTTP calls to verify image uploads, request shape, polling, download and validation. They do not spend credits or verify live generation. To test live, set your API key and run a generation with your photos.

## Scope and limitations

This is a local single-user demonstration, not a public SaaS deployment. Job IDs are held in memory and lost on restart. No auth, database, background workers or persistent gallery. Polling stops after five minutes; if it times out, check the upstream job before starting a new paid generation. Images are sent to The New Black AI and hosted by the provider; its data retention policies apply. Do not use photos without permission. Do not expose this local server publicly without adding authentication, request-body limits at the edge, rate/credit limits, session-level authorization, and privacy/data lifecycle controls.
