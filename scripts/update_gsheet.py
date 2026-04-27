"""
Upload kết quả pipeline lên Google Sheet + ảnh crop lên GCS.
Dùng Service Account — không cần login.

Usage:
    python update_gsheet.py --prefix vay
    python update_gsheet.py --prefix vay --sheet-id "1ABC...xyz"

Cập nhật: 2026-04-26
"""
import argparse
import json
import sys
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials
from google.cloud import storage as gcs

sys.stdout.reconfigure(encoding="utf-8")

ap = argparse.ArgumentParser()
ap.add_argument("--prefix", required=True)
ap.add_argument("--sheet-id", default="", help="Sheet có sẵn (trống → tạo mới)")
ap.add_argument("--share-email", default="")
ap.add_argument("--sa-file", default="config/service_account.json")
ap.add_argument("--bucket", default="aff2268")
ARGS = ap.parse_args()

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/devstorage.read_write",
]

PREFIX        = ARGS.prefix
DATA_DIR      = Path(f"data/{PREFIX}")
PRODUCTS_FILE = DATA_DIR / "products.json"
PROMPTS_FILE  = DATA_DIR / "prompts.json"
CROP_DIR      = DATA_DIR / "crops"
GCS_PREFIX    = f"crops/{PREFIX}"


def get_creds():
    return Credentials.from_service_account_file(ARGS.sa_file, scopes=SCOPES)


def upload_images(creds) -> dict:
    client = gcs.Client(credentials=creds, project="advance-honor-276314")
    bucket = client.bucket(ARGS.bucket)

    file_map = {}
    crops = sorted(CROP_DIR.glob("*.jpg"))
    for img_path in crops:
        iid = img_path.stem.split("_", 1)[1]
        blob_name = f"{GCS_PREFIX}/{img_path.name}"
        blob = bucket.blob(blob_name)

        if blob.exists():
            print(f"  [gcs] {img_path.name} — đã có")
        else:
            blob.upload_from_filename(str(img_path), content_type="image/jpeg")
            print(f"  [gcs] {img_path.name} → uploaded")

        file_map[iid] = blob.public_url

    return file_map


def main():
    if not Path(ARGS.sa_file).exists():
        print(f"[!] Không tìm thấy {ARGS.sa_file}")
        return

    creds = get_creds()
    gc = gspread.authorize(creds)

    # ── Upload ảnh lên GCS ──
    crop_count = len(list(CROP_DIR.glob("*.jpg")))
    print(f"[*] Upload {crop_count} ảnh lên GCS (gs://{ARGS.bucket}/{GCS_PREFIX}/)...")
    img_urls = upload_images(creds)

    # ── Sheet ──
    if ARGS.sheet_id:
        sh = gc.open_by_key(ARGS.sheet_id)
        print(f"[*] Mở sheet: {sh.title}")
    else:
        title = f"Shopee {PREFIX} — {crop_count} sản phẩm"
        sh = gc.create(title)
        if ARGS.share_email:
            sh.share(ARGS.share_email, perm_type="user", role="writer")
            print(f"    Shared → {ARGS.share_email}")
        sh.share("", perm_type="anyone", role="reader")
        print(f"[*] Tạo sheet mới: {title}")

    ws_name = PREFIX
    try:
        ws = sh.worksheet(ws_name)
        ws.clear()
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=ws_name, rows=100, cols=10)

    # ── Data ──
    products = json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    prompts = {}
    if PROMPTS_FILE.exists():
        prompts = json.loads(PROMPTS_FILE.read_text(encoding="utf-8"))

    headers = ["#", "Ảnh Crop", "Title", "Price", "Commission %",
               "CLIP Prompt", "Item ID", "Thumbnail"]
    rows = []
    for i, p in enumerate(products, 1):
        iid = str(p.get("item_id", ""))
        crop_url = img_urls.get(iid, "")
        thumb_url = p.get("img", "")
        rows.append([
            i,
            f'=IMAGE("{crop_url}")' if crop_url else "",
            p.get("title", ""),
            p.get("price", ""),
            p.get("commission", ""),
            prompts.get(iid, ""),
            iid,
            f'=IMAGE("{thumb_url}")' if thumb_url else "",
        ])

    print(f"[*] Ghi {len(rows)} sản phẩm...")
    ws.update(values=[headers] + rows, range_name="A1",
              value_input_option="USER_ENTERED")

    # ── Format ──
    ws.format("A1:H1", {
        "textFormat": {"bold": True},
        "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.95},
    })

    ws_id = ws.id
    requests_body = []

    for row_idx in range(1, len(rows) + 1):
        requests_body.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "ROWS",
                          "startIndex": row_idx, "endIndex": row_idx + 1},
                "properties": {"pixelSize": 150},
                "fields": "pixelSize",
            }
        })

    col_widths = [30, 160, 350, 80, 90, 250, 120, 160]
    for col_idx, w in enumerate(col_widths):
        requests_body.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws_id, "dimension": "COLUMNS",
                          "startIndex": col_idx, "endIndex": col_idx + 1},
                "properties": {"pixelSize": w},
                "fields": "pixelSize",
            }
        })

    sh.batch_update({"requests": requests_body})

    print(f"\n[*] Done — https://docs.google.com/spreadsheets/d/{sh.id}")


if __name__ == "__main__":
    main()
