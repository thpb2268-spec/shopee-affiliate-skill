---
name: shopee-affiliate
description: Run the Shopee affiliate product pipeline — search affiliate products by keyword, scrape product galleries, use CLIP+CLIPSeg AI to select and crop the best product images, and upload results to Google Sheets with GCS-hosted images. Trigger when asked to find Shopee affiliate products, scrape Shopee product images, crop product photos with AI, or upload affiliate data to Google Sheets. Also use for "chạy pipeline", "tìm sản phẩm affiliate", "scrape shopee", "crop ảnh sản phẩm", "upload sheet".
---

# Shopee Affiliate Pipeline

4-phase pipeline: affiliate search → gallery scrape → AI crop → Google Sheet upload.

## Quick start

```bash
python {baseDir}/scripts/pipeline.py --keyword "váy" --prefix vay --top 20 --sheet-id "1ABC..."
```

Skip Phase 4 by omitting `--sheet-id`. Run a single phase with `--phase N`. Force re-run with `--force`.

## Phases

| Phase | Action | Browser needed |
|-------|--------|----------------|
| 1 | Search affiliate.shopee.vn, extract top N by commission, get shop_ids | Yes (`profiles/affiliate/`) |
| 2 | Scrape gallery images from shopee.vn product pages | Yes (anon profile, auto-created) |
| 3 | CLIP score + CLIPSeg segment + crop best image per product | No |
| 4 | Upload crops to GCS, write Google Sheet with =IMAGE() | No |

Each phase is idempotent — skips if output exists. Use `--force` to override.

## Arguments

| Arg | Required | Default | Description |
|-----|----------|---------|-------------|
| `--keyword` | Yes | — | Search keyword (Vietnamese) |
| `--prefix` | Yes | — | Data subfolder name |
| `--top` | No | 20 | Top N products by commission |
| `--phase` | No | all | Run only phase 1/2/3/4 |
| `--force` | No | false | Ignore cached output |
| `--sheet-id` | No | — | Google Sheet ID for Phase 4 |
| `--bucket` | No | aff2268 | GCS bucket name |
| `--sa-file` | No | config/service_account.json | Service Account key path |

## Phase 3 — AI details

1. Local LLM translates Vietnamese product titles → English CLIP prompts
2. CLIP ranks images by text similarity (with negative penalty for size charts/fabric textures)
3. CLIPSeg segments clothing region, crops with 12% padding
4. Two-pass retry: if mask < 10% → simplified prompt → re-score → re-segment
5. Fallback: uncropped top CLIP image

Read `references/setup.md` for LLM server and model configuration.

## Phase 4 — Sheet format

Columns: `#`, `Ảnh Crop`, `Title`, `Price`, `Commission %`, `CLIP Prompt`, `Item ID`, `Thumbnail`

Crop images hosted on GCS (public bucket), embedded via `=IMAGE()`.

## Standalone Sheet upload

```bash
python {baseDir}/scripts/update_gsheet.py --prefix vay --sheet-id "1ABC..."
```

## Data structure

All output goes to `data/{prefix}/`:
- `products.json` — top N products
- `shop_ids.json` — item_id → shop_id map
- `galleries.json` — item_id → image URLs
- `prompts.json` — item_id → CLIP prompt cache
- `images/{item_id}/` — downloaded gallery images
- `crops/` — AI-cropped final images

## Setup

Read `references/setup.md` for:
- Python dependencies and LLM server
- Chrome profile setup (affiliate login)
- Google Cloud (GCS bucket + Service Account)

## Anti-bot

Read `references/anti-bot.md` for:
- Stealth JS injection details
- SPC_* cookie refresh mechanism
- Auto-recovery on detection
