# Setup Guide

## Python dependencies

```bash
pip install nodriver torch torchvision transformers openai Pillow numpy gspread google-auth google-cloud-storage google-api-python-client
```

| Library | Purpose |
|---------|---------|
| nodriver | Browser automation (Chrome, no chromedriver) |
| torch + transformers | CLIP + CLIPSeg models |
| openai | Local LLM via OpenAI-compatible API |
| Pillow | Image processing |
| gspread + google-auth | Google Sheets via Service Account |
| google-cloud-storage | Upload images to GCS |

## LLM server

Phase 3 requires a local LLM at `http://localhost:20128/v1` (OpenAI-compatible API, model name `combo`).

Used to translate Vietnamese Shopee titles → English CLIP prompts.

To change the endpoint, edit these constants in `pipeline.py`:
```python
LLM_BASE_URL = "http://localhost:20128/v1"
LLM_MODEL    = "combo"
```

## AI models (auto-downloaded on first run)

- **CLIP**: `openai/clip-vit-base-patch32` — image-text similarity scoring
- **CLIPSeg**: `CIDAS/clipseg-rd64-refined` — text-guided image segmentation

Models are cached by HuggingFace transformers (~500MB total).

## Chrome profiles

| Profile | Purpose | Setup |
|---------|---------|-------|
| `profiles/affiliate/` | Logged-in affiliate.shopee.vn session | Manual: open Chrome with this profile, log in once |
| `profiles/pipeline_anon/` | Anonymous scraping profile | Auto-created and destroyed each pipeline run |

The affiliate profile path is hardcoded in `pipeline.py` — update `AFF_PROFILE` if your project is in a different directory.

## Google Cloud (Phase 4)

### GCS bucket

1. Create a bucket in Google Cloud Console (e.g., `aff2268`)
2. Disable "Prevent public access" on the bucket
3. Add IAM: principal `allUsers`, role `Storage Object Viewer`
4. This makes `=IMAGE()` URLs work in Google Sheets

### Service Account

1. Create a Service Account in GCP
2. Grant roles: Storage Object Admin (for upload), no Drive quota needed
3. Download JSON key → save as `config/service_account.json`
4. Create a Google Sheet manually, share with the SA email (Editor role)

The SA **cannot create new Sheets** (Drive quota = 0). Always create sheets manually and pass `--sheet-id`.

### Current config

| Item | Value |
|------|-------|
| GCP Project | `advance-honor-276314` |
| Service Account | `test-256@advance-honor-276314.iam.gserviceaccount.com` |
| GCS Bucket | `aff2268` (public read) |
| SA Key | `config/service_account.json` |
