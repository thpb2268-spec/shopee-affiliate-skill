"""
Pipeline: Shopee affiliate → gallery → download → CLIP+CLIPSeg crop → Google Sheet.
Usage: python pipeline.py --keyword "váy" --prefix vay --top 20
"""
import argparse
import asyncio
import json
import re
import shutil
import sys
from pathlib import Path
from urllib.request import Request, urlopen

sys.stdout.reconfigure(encoding="utf-8")

# ── Args ─────────────────────────────────────────────────────────────────
ap = argparse.ArgumentParser()
ap.add_argument("--keyword", required=True)
ap.add_argument("--prefix", required=True)
ap.add_argument("--top", type=int, default=20)
ap.add_argument("--force", action="store_true", help="Re-run tất cả phase")
ap.add_argument("--phase", type=int, choices=[1, 2, 3, 4], help="Chỉ chạy phase này")
ap.add_argument("--sheet-id", default="", help="Google Sheet ID (Phase 4)")
ap.add_argument("--bucket", default="aff2268", help="GCS bucket (Phase 4)")
ap.add_argument("--sa-file", default="config/service_account.json", help="Service account JSON")
ARGS = ap.parse_args()

# ── Paths ────────────────────────────────────────────────────────────────
PREFIX          = ARGS.prefix
DATA_DIR        = Path(f"data/{PREFIX}")
PRODUCTS_FILE   = DATA_DIR / "products.json"
SHOP_IDS_FILE   = DATA_DIR / "shop_ids.json"
GALLERIES_FILE  = DATA_DIR / "galleries.json"
IMG_DIR         = DATA_DIR / "images"
CROP_DIR        = DATA_DIR / "crops"
PROMPT_CACHE    = DATA_DIR / "prompts.json"

SCRIPT_DIR      = Path(__file__).resolve().parent
AFF_PROFILE     = Path("profiles/affiliate").resolve()
ANON_PROFILE    = Path("profiles/pipeline_anon").resolve()
STEALTH_JS_PATH = SCRIPT_DIR / "stealth_scripts.js"

NOISE_STORES    = {"vn-11134258", "sg-11134004", "vn-50009109"}
UA              = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

# ── AI config ────────────────────────────────────────────────────────────
LLM_BASE_URL     = "http://localhost:20128/v1"
LLM_MODEL        = "combo"
CLIP_MODEL_ID    = "openai/clip-vit-base-patch32"
CLIPSEG_MODEL_ID = "CIDAS/clipseg-rd64-refined"
CLIP_TOP_N       = 3
PAD_RATIO        = 0.12
PAD_MIN          = 20
NEG_WEIGHT       = 0.3
NEG_PROMPT       = "close-up detail of fabric texture, size chart, product specification grid"
COOKIE_REFRESH_INTERVAL = 5
GCS_PROJECT             = "advance-honor-276314"


# ═════════════════════════════════════════════════════════════════════════
#  PHASE 1 — Affiliate search + shop_ids
# ═════════════════════════════════════════════════════════════════════════

async def _js_eval(page, code: str):
    raw = await page.evaluate(code)
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return raw
    return raw


async def _aff_search(page, keyword: str):
    print(f"  [search] keyword = {keyword!r}")
    for _ in range(20):
        exists = await page.evaluate("!!document.querySelector('input.ant-input')")
        if exists:
            break
        await asyncio.sleep(0.5)

    await page.evaluate(f"""
    (() => {{
        const input = document.querySelector('input.ant-input');
        if (!input) return;
        const setter = Object.getOwnPropertyDescriptor(
            window.HTMLInputElement.prototype, 'value').set;
        setter.call(input, {json.dumps(keyword)});
        input.dispatchEvent(new Event('input', {{ bubbles: true }}));
        input.dispatchEvent(new Event('change', {{ bubbles: true }}));
    }})()
    """)
    await asyncio.sleep(1)

    await page.evaluate(r"""
    (() => {
        const btn = [...document.querySelectorAll('button')]
            .find(b => /search|tìm/i.test(b.innerText) || b.querySelector('svg'));
        if (btn) { btn.click(); return; }
        const input = document.querySelector('input.ant-input');
        if (input) {
            input.dispatchEvent(new KeyboardEvent('keydown',
                {key:'Enter',keyCode:13,bubbles:true}));
            input.dispatchEvent(new KeyboardEvent('keyup',
                {key:'Enter',keyCode:13,bubbles:true}));
        }
    })()
    """)


async def _aff_scroll(page, target=100, max_rounds=40):
    prev_count = 0
    stale = 0
    count = 0
    for _ in range(max_rounds):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(2)
        count = await page.evaluate(
            "document.querySelectorAll('.product-offer-item, .AffiliateItemCard').length"
        )
        print(f"    cards: {count}", end="\r")
        if count >= target:
            break
        if count == prev_count:
            stale += 1
            if stale >= 3:
                break
        else:
            stale = 0
        prev_count = count
    print(f"    cards loaded: {count}      ")
    await page.evaluate("window.scrollTo(0, 0)")
    await asyncio.sleep(1)


async def _aff_extract(page):
    js = r"""
    JSON.stringify((() => {
        const cards = document.querySelectorAll(
            '.product-offer-item, .AffiliateItemCard');
        const seen = new Set(), out = [];
        cards.forEach(card => {
            const c = card.querySelector('.ItemCard__container') || card;
            if (seen.has(c)) return;
            seen.add(c);
            const name = (card.querySelector('.ItemCard__name') || {}).innerText || '';
            const priceEl = card.querySelector('.ItemCard__price');
            const price = priceEl ? priceEl.innerText.replace(/\s+/g,' ').trim() : '';
            const comm = (card.querySelector('.commRate') || {}).innerText || '';
            const a = card.querySelector('a[href]');
            const href = a ? a.href : '';
            const img = (card.querySelector('.ItemCard__image img, img') || {}).src || '';
            out.push({name:name.trim(), price, commRate:comm.trim(), href, img});
        });
        return out;
    })())
    """
    return await _js_eval(page, js)


def _parse_commission(s: str) -> float:
    if not s:
        return -1.0
    m = re.findall(r"([\d.,]+)\s*%", s)
    if not m:
        return -1.0
    nums = []
    for v in m:
        try:
            nums.append(float(v.replace(",", ".")))
        except Exception:
            pass
    return max(nums) if nums else -1.0


async def _aff_get_shop_id(page, iid: int) -> int | None:
    await page.get(f"https://affiliate.shopee.vn/offer/product_offer/{iid}")
    await asyncio.sleep(4)
    href = await _js_eval(page, r"""
    JSON.stringify((() => {
        const a = [...document.querySelectorAll('a[href]')]
            .find(x => /shopee\.vn\/product\/\d+\/\d+/.test(x.href));
        return a ? a.href : '';
    })())
    """)
    m = re.search(r"/product/(\d+)/(\d+)", href or "")
    return int(m.group(1)) if m else None


async def phase1(keyword: str, top_n: int):
    import nodriver as uc

    print(f"\n{'='*60}")
    print(f"  PHASE 1 — Affiliate search + shop_ids")
    print(f"  keyword={keyword!r}  top={top_n}")
    print(f"{'='*60}")

    AFF_PROFILE.mkdir(exist_ok=True)
    browser = await uc.start(headless=False, user_data_dir=str(AFF_PROFILE))
    try:
        page = await browser.get("https://affiliate.shopee.vn/offer/product_offer")
        await asyncio.sleep(5)

        url_now = await page.evaluate("location.href")
        if "login" in url_now:
            print("  [!] Cần login affiliate. Đợi tối đa 600s...")
            for _ in range(600):
                await asyncio.sleep(1)
                url_now = await page.evaluate("location.href")
                if "affiliate.shopee.vn" in url_now and "login" not in url_now:
                    break
            else:
                print("  [!] Timeout login → dừng")
                return
            await asyncio.sleep(5)

        # ── Search ──
        await _aff_search(page, keyword)
        print("  [*] Đợi kết quả...")
        for _ in range(30):
            await asyncio.sleep(1)
            first = await page.evaluate(
                "document.querySelector('.ItemCard__name')?.innerText || ''")
            if first:
                print(f"    Đã load: {first[:50]}")
                break
        await asyncio.sleep(2)
        await _aff_scroll(page, target=100)

        cards = await _aff_extract(page)
        print(f"  [*] {len(cards)} cards extracted")

        parsed = []
        for c in cards:
            iid = ""
            m = re.search(r"/offer/product_offer/(\d+)", c.get("href", ""))
            if m:
                iid = m.group(1)
            parsed.append({
                "title": c.get("name", ""),
                "price": c.get("price", ""),
                "commission_text": c.get("commRate", ""),
                "commission": _parse_commission(c.get("commRate", "")),
                "item_id": iid,
                "href": c.get("href", ""),
                "img": c.get("img", ""),
            })

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        parsed.sort(key=lambda x: x["commission"], reverse=True)
        top = parsed[:top_n]
        PRODUCTS_FILE.write_text(
            json.dumps(top, ensure_ascii=False, indent=2), encoding="utf-8")

        print(f"\n  TOP {len(top)} hoa hồng cao nhất:")
        for i, p in enumerate(top, 1):
            print(f"  {i:2d}. [{p['commission']}%] {p['title'][:60]}")

        # ── Shop IDs ──
        print(f"\n  [*] Lấy shop_id cho {len(top)} sản phẩm...")
        cached_ids = {}
        if SHOP_IDS_FILE.exists():
            cached_ids = json.loads(SHOP_IDS_FILE.read_text(encoding="utf-8"))

        for p in top:
            iid = p.get("item_id")
            if not iid or cached_ids.get(str(iid)):
                continue
            try:
                sid = await _aff_get_shop_id(page, int(iid))
                cached_ids[str(iid)] = sid
                print(f"    {iid} → shop_id={sid}")
            except Exception as e:
                print(f"    {iid} ERR: {e}")
                cached_ids[str(iid)] = None

        SHOP_IDS_FILE.write_text(
            json.dumps(cached_ids, indent=2), encoding="utf-8")
        print(f"  [*] Phase 1 done → {PRODUCTS_FILE}, {SHOP_IDS_FILE}")
    finally:
        browser.stop()


# ═════════════════════════════════════════════════════════════════════════
#  PHASE 2 — Gallery scrape + download
# ═════════════════════════════════════════════════════════════════════════

def _extract_gallery(html_src: str) -> list[str]:
    all_ids: set[str] = set()
    for block_m in re.finditer(r'"images":\[([^\]]+)\]', html_src):
        for id_m in re.finditer(
            r'"([a-z0-9]{2}-\d{6,}-[0-9a-z]{4,}-[0-9a-z]+|[a-f0-9]{32})"',
            block_m.group(1),
        ):
            img_id = id_m.group(1)
            store = "-".join(img_id.split("-")[:2]) if "-" in img_id else ""
            if store not in NOISE_STORES:
                all_ids.add(img_id)
    return [f"https://down-vn.img.susercontent.com/file/{i}" for i in all_ids]


def _download(url: str, dst: Path) -> bool:
    if dst.exists() and dst.stat().st_size > 3000:
        return True
    try:
        req = Request(url, headers={"User-Agent": UA, "Referer": "https://shopee.vn/"})
        with urlopen(req, timeout=20) as r:
            dst.write_bytes(r.read())
        return True
    except Exception as e:
        print(f"      DL fail {dst.name}: {e}")
        return False


async def _stealth_inject(page):
    import nodriver.cdp.page as cdp_page
    js = STEALTH_JS_PATH.read_text(encoding="utf-8")
    await page.send(cdp_page.add_script_to_evaluate_on_new_document(js))


async def _warmup(page):
    print("  [warmup] homepage...")
    await page.get("https://shopee.vn")
    await asyncio.sleep(7)
    for _ in range(3):
        await page.evaluate("window.scrollBy(0, window.innerHeight * 0.5)")
        await asyncio.sleep(1.2)
    await asyncio.sleep(2)

    print("  [warmup] category...")
    await page.get("https://shopee.vn/Thời-Trang-Nữ-cat.11036481")
    await asyncio.sleep(5)
    for _ in range(2):
        await page.evaluate("window.scrollBy(0, window.innerHeight * 0.5)")
        await asyncio.sleep(1.0)
    await asyncio.sleep(2)


async def _refresh_cookies(page):
    print("  [cookie refresh] reload homepage...")
    await page.get("https://shopee.vn")
    await asyncio.sleep(5)
    await page.evaluate("window.scrollBy(0, 300)")
    await asyncio.sleep(2)


async def _create_anon_profile():
    if ANON_PROFILE.exists() and any(ANON_PROFILE.iterdir()):
        shutil.rmtree(ANON_PROFILE)
        print(f"  [profile] Xóa profile cũ: {ANON_PROFILE}")
    ANON_PROFILE.mkdir(parents=True, exist_ok=True)
    print(f"  [profile] Tạo mới: {ANON_PROFILE}")


async def phase2():
    import nodriver as uc

    products = json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    shop_ids = json.loads(SHOP_IDS_FILE.read_text(encoding="utf-8"))

    print(f"\n{'='*60}")
    print(f"  PHASE 2 — Gallery scrape + download")
    print(f"  {len(products)} sản phẩm")
    print(f"{'='*60}")

    # ── Tạo anon profile mới + stealth + warmup ──
    await _create_anon_profile()
    browser = await uc.start(headless=False, user_data_dir=str(ANON_PROFILE))
    page = browser.main_tab

    try:
        await _stealth_inject(page)
        await _warmup(page)

        # ── Scrape galleries ──
        galleries = {}
        if GALLERIES_FILE.exists():
            galleries = json.loads(GALLERIES_FILE.read_text(encoding="utf-8"))

        scrape_count = 0
        for i, p in enumerate(products, 1):
            iid = str(p.get("item_id", ""))
            if not iid:
                continue
            if iid in galleries and galleries[iid]:
                print(f"  [{i:2d}] {iid} — cached ({len(galleries[iid])} ảnh)")
                continue

            sid = shop_ids.get(iid)
            print(f"  [{i:2d}] {iid}", end="")

            if not sid:
                print(" — no shop_id → thumbnail")
                galleries[iid] = [p["img"]] if p.get("img") else []
                continue

            # Cookie refresh mỗi N sản phẩm
            scrape_count += 1
            if scrape_count > 1 and scrape_count % COOKIE_REFRESH_INTERVAL == 0:
                await _refresh_cookies(page)

            try:
                await page.get("about:blank")
                await asyncio.sleep(0.5)
                await page.get(f"https://shopee.vn/product/{sid}/{iid}")
                await asyncio.sleep(5)

                # Check redirect login → recovery
                url_now = await page.evaluate("location.href")
                if "login" in url_now or "verify" in url_now:
                    print(f" — bị redirect ({url_now[:50]})")
                    print("  [recovery] Tạo lại profile...")
                    browser.stop()
                    await _create_anon_profile()
                    browser = await uc.start(
                        headless=False, user_data_dir=str(ANON_PROFILE))
                    page = browser.main_tab
                    await _stealth_inject(page)
                    await _warmup(page)
                    # Retry sản phẩm này
                    await page.get(f"https://shopee.vn/product/{sid}/{iid}")
                    await asyncio.sleep(5)
                    url_now = await page.evaluate("location.href")
                    if "login" in url_now:
                        print(f"  [!] Vẫn bị redirect → dùng thumbnail")
                        galleries[iid] = [p["img"]] if p.get("img") else []
                        continue

                html = await page.evaluate("document.documentElement.outerHTML")
                urls = _extract_gallery(html)
                if not urls and p.get("img"):
                    urls = [p["img"]]
                galleries[iid] = urls
                print(f" — {len(urls)} ảnh")
            except Exception as e:
                print(f" — ERR: {e}")
                galleries[iid] = [p["img"]] if p.get("img") else []

            await asyncio.sleep(3)

        GALLERIES_FILE.write_text(
            json.dumps(galleries, ensure_ascii=False, indent=2), encoding="utf-8")

    finally:
        browser.stop()

    # ── Download ảnh ──
    print(f"\n  [download] {sum(len(v) for v in galleries.values())} ảnh...")
    total_dl = 0
    for iid, urls in galleries.items():
        sp_dir = IMG_DIR / iid
        sp_dir.mkdir(parents=True, exist_ok=True)
        for j, url in enumerate(urls):
            dst = sp_dir / f"{j:03d}.jpg"
            if _download(url, dst):
                total_dl += 1
    print(f"  [*] Phase 2 done — {total_dl} ảnh → {IMG_DIR}")


# ═════════════════════════════════════════════════════════════════════════
#  PHASE 3 — AI detect + crop (CLIP + CLIPSeg)
# ═════════════════════════════════════════════════════════════════════════

def _generate_prompts(products, cache_path):
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        missing = [p for p in products if str(p.get("item_id")) not in cached]
        if not missing:
            print(f"  [*] Prompt cache loaded ({len(cached)} items)")
            return cached
        print(f"  [*] Cache {len(cached)}, {len(missing)} new")
    else:
        cached = {}
        missing = products

    from openai import OpenAI
    client = OpenAI(base_url=LLM_BASE_URL, api_key="none")
    batch_size = 20
    for i in range(0, len(missing), batch_size):
        batch = missing[i:i+batch_size]
        numbered = "\n".join(
            f'{j+1}. {p.get("title", "clothing")}' for j, p in enumerate(batch))
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[{"role": "user", "content": (
                "Tóm tắt mỗi title sản phẩm Shopee dưới đây thành 1 dòng tiếng Anh "
                "ngắn gọn mô tả sản phẩm (dùng cho CLIP image search). "
                "Chỉ giữ: loại sản phẩm, giới tính, màu, kiểu dáng. "
                "Bỏ brand, SEO spam, size.\n\n"
                "Format: số thứ tự. mô tả tiếng Anh\n\n" + numbered
            )}],
            temperature=0.3,
        )
        lines = resp.choices[0].message.content.strip().split("\n")
        for j, p in enumerate(batch):
            iid = str(p.get("item_id"))
            desc = "clothing"
            for line in lines:
                line = line.strip()
                if line.startswith(f"{j+1}."):
                    desc = line.split(".", 1)[1].strip()
                    break
            cached[iid] = desc

    cache_path.write_text(
        json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [*] Prompts cached → {cache_path}")
    return cached


def _generate_simple_prompt(title):
    from openai import OpenAI
    client = OpenAI(base_url=LLM_BASE_URL, api_key="none")
    resp = client.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "user", "content": (
            "Dịch title sản phẩm Shopee sau thành 1 dòng tiếng Anh ngắn gọn. "
            "Chỉ giữ: loại sản phẩm và giới tính. "
            "Bỏ hết màu sắc, kiểu dáng, chất liệu, brand, SEO spam, size.\n\n"
            + title
        )}],
        temperature=0.3,
    )
    return resp.choices[0].message.content.strip()


def _clip_score_images(clip_model, clip_proc, paths, text_prompt, device):
    import torch
    from PIL import Image
    scores = []
    prompts = [text_prompt, NEG_PROMPT]
    text_inputs = clip_proc(text=prompts, return_tensors="pt", padding=True).to(device)
    with torch.no_grad():
        text_feats = clip_model.get_text_features(**text_inputs)
        text_feats = text_feats / text_feats.norm(dim=-1, keepdim=True)

    for path in paths:
        try:
            image = Image.open(path).convert("RGB")
            img_inputs = clip_proc(images=image, return_tensors="pt").to(device)
            with torch.no_grad():
                img_feat = clip_model.get_image_features(**img_inputs)
                img_feat = img_feat / img_feat.norm(dim=-1, keepdim=True)
            sims = (img_feat @ text_feats.T).squeeze().tolist()
            final = sims[0] - NEG_WEIGHT * sims[1]
            scores.append((final, path))
        except Exception as e:
            print(f"      CLIP fail {path.name}: {e}")
    scores.sort(key=lambda x: x[0], reverse=True)
    return scores


def _clipseg_segment(seg_model, seg_proc, image, prompts, device):
    import torch
    inputs = seg_proc(
        text=prompts, images=[image] * len(prompts),
        return_tensors="pt", padding=True,
    ).to(device)
    with torch.no_grad():
        outputs = seg_model(**inputs)
    masks = torch.sigmoid(outputs.logits)
    combined = masks.max(dim=0).values
    W, H = image.size
    mask_resized = torch.nn.functional.interpolate(
        combined.unsqueeze(0).unsqueeze(0), size=(H, W),
        mode="bilinear", align_corners=False,
    )[0, 0]
    return mask_resized.cpu().numpy()


def _mask_to_bbox(mask, threshold):
    import numpy as np
    binary = mask > threshold
    if not binary.any():
        return None
    rows = np.any(binary, axis=1)
    cols = np.any(binary, axis=0)
    y1, y2 = np.where(rows)[0][[0, -1]]
    x1, x2 = np.where(cols)[0][[0, -1]]
    if (x2 - x1) < 50 or (y2 - y1) < 50:
        return None
    return [int(x1), int(y1), int(x2), int(y2)]


def _crop_with_pad(img, box):
    x1, y1, x2, y2 = box
    W, H = img.size
    bw, bh = x2 - x1, y2 - y1
    px = max(PAD_MIN, int(bw * PAD_RATIO))
    py = max(PAD_MIN, int(bh * PAD_RATIO))
    return img.crop((max(0, x1-px), max(0, y1-py),
                     min(W, x2+px), min(H, y2+py)))


def _try_segment(seg_model, seg_proc, image, seg_prompts, device):
    import numpy as np
    try:
        mask = _clipseg_segment(seg_model, seg_proc, image, seg_prompts, device)
    except Exception:
        return None

    for thresh in [0.5, 0.4, 0.3, 0.2, 0.15]:
        box = _mask_to_bbox(mask, threshold=thresh)
        if box is not None:
            W, H = image.size
            mask_cov = float((mask > thresh).sum()) / (W * H)
            if mask_cov < 0.10:
                return "low_mask"
            crop = _crop_with_pad(image, box)
            return crop, box, thresh, mask_cov
    return None


def phase3():
    import torch
    import numpy as np
    from PIL import Image
    from openai import OpenAI
    from transformers import (
        CLIPProcessor, CLIPModel,
        CLIPSegProcessor, CLIPSegForImageSegmentation,
    )

    products = json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    galleries = json.loads(GALLERIES_FILE.read_text(encoding="utf-8"))
    iid_to_prod = {str(p["item_id"]): p for p in products if p.get("item_id")}

    print(f"\n{'='*60}")
    print(f"  PHASE 3 — AI detect + crop")
    print(f"  {len(galleries)} sản phẩm")
    print(f"{'='*60}")

    device = "cuda" if torch.cuda.is_available() else "cpu"

    print(f"  [*] LLM prompts...")
    prompt_map = _generate_prompts(products, PROMPT_CACHE)

    print(f"  [*] Loading CLIP → {device}")
    clip_model = CLIPModel.from_pretrained(CLIP_MODEL_ID).to(device)
    clip_model.eval()
    clip_proc = CLIPProcessor.from_pretrained(CLIP_MODEL_ID)

    print(f"  [*] Loading CLIPSeg → {device}")
    seg_model = CLIPSegForImageSegmentation.from_pretrained(CLIPSEG_MODEL_ID).to(device)
    seg_model.eval()
    seg_proc = CLIPSegProcessor.from_pretrained(CLIPSEG_MODEL_ID)
    print("  [*] Models ready\n")

    CROP_DIR.mkdir(parents=True, exist_ok=True)

    for idx, (iid, _) in enumerate(galleries.items(), 1):
        p     = iid_to_prod.get(iid, {})
        title = p.get("title", "")
        desc  = prompt_map.get(iid, "clothing")

        clip_prompt = f"a product photo of {desc.lower()}"
        seg_prompts = [desc.lower(), "clothing"]

        sp_dir = IMG_DIR / iid
        if not sp_dir.exists():
            continue
        paths = sorted(sp_dir.glob("*.jpg"))
        if not paths:
            continue

        print(f"  [{idx:2d}] {iid}  ({len(paths)} imgs)")
        print(f"      title: {title[:70]}")
        print(f"      desc : {desc}")

        ranked = _clip_score_images(clip_model, clip_proc, paths, clip_prompt, device)
        for rank, (sim, path) in enumerate(ranked[:5], 1):
            tag = " ★" if rank == 1 else ""
            print(f"      clip r{rank}: {path.name} sim={sim:.4f}{tag}")

        out = CROP_DIR / f"{idx:02d}_{iid}.jpg"
        saved = False

        # ── Pass 1: prompt đầy đủ ──
        for sim, path in ranked[:CLIP_TOP_N]:
            image = Image.open(path).convert("RGB")
            result = _try_segment(seg_model, seg_proc, image, seg_prompts, device)
            if result is None:
                print(f"      {path.name}: no mask, skip")
                continue
            if result == "low_mask":
                print(f"      {path.name}: mask < 10%, retry simple prompt")
                break
            crop, box, thresh, mask_cov = result
            crop.save(out, quality=92)
            print(f"      → {path.name} thresh={thresh} mask={mask_cov:.1%} "
                  f"box={box} → {out.name}")
            saved = True
            break

        # ── Pass 2: prompt đơn giản ──
        if not saved:
            simple_desc = _generate_simple_prompt(title)
            print(f"      [retry] simple: {simple_desc}")
            clip_prompt2 = f"a product photo of {simple_desc.lower()}"
            seg_prompts2 = [simple_desc.lower(), "clothing"]

            ranked2 = _clip_score_images(
                clip_model, clip_proc, paths, clip_prompt2, device)
            for rank, (sim, path) in enumerate(ranked2[:3], 1):
                print(f"      retry r{rank}: {path.name} sim={sim:.4f}")

            for sim, path in ranked2[:CLIP_TOP_N]:
                image = Image.open(path).convert("RGB")
                result = _try_segment(
                    seg_model, seg_proc, image, seg_prompts2, device)
                if result is None or result == "low_mask":
                    continue
                crop, box, thresh, mask_cov = result
                crop.save(out, quality=92)
                print(f"      → {path.name} thresh={thresh} mask={mask_cov:.1%} "
                      f"box={box} [retry] → {out.name}")
                saved = True
                break

        # ── Fallback: ảnh CLIP #1 không crop ──
        if not saved and ranked:
            sim, path = ranked[0]
            Image.open(path).convert("RGB").save(out, quality=92)
            print(f"      → {path.name} [no_seg fallback] → {out.name}")

    print(f"\n  [*] Phase 3 done → {CROP_DIR}")


# ═════════════════════════════════════════════════════════════════════════
#  PHASE 4 — Upload Google Sheet + GCS
# ═════════════════════════════════════════════════════════════════════════

def _gcs_upload_images(creds, bucket_name: str) -> dict:
    from google.cloud import storage as gcs
    client = gcs.Client(credentials=creds, project=GCS_PROJECT)
    bucket = client.bucket(bucket_name)
    gcs_prefix = f"crops/{PREFIX}"

    file_map = {}
    crops = sorted(CROP_DIR.glob("*.jpg"))
    for img_path in crops:
        iid = img_path.stem.split("_", 1)[1]
        blob_name = f"{gcs_prefix}/{img_path.name}"
        blob = bucket.blob(blob_name)
        if blob.exists():
            print(f"    [gcs] {img_path.name} — đã có")
        else:
            blob.upload_from_filename(str(img_path), content_type="image/jpeg")
            print(f"    [gcs] {img_path.name} → uploaded")
        file_map[iid] = blob.public_url
    return file_map


def phase4():
    import gspread
    from google.oauth2.service_account import Credentials

    sa_path = Path(ARGS.sa_file)
    if not sa_path.exists():
        print(f"  [!] Không tìm thấy {sa_path}")
        return

    print(f"\n{'='*60}")
    print(f"  PHASE 4 — Google Sheet + GCS")
    print(f"{'='*60}")

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
        "https://www.googleapis.com/auth/devstorage.read_write",
    ]
    creds = Credentials.from_service_account_file(str(sa_path), scopes=scopes)

    # ── Upload ảnh lên GCS ──
    crop_count = len(list(CROP_DIR.glob("*.jpg")))
    print(f"  [*] Upload {crop_count} ảnh lên GCS (gs://{ARGS.bucket}/crops/{PREFIX}/)...")
    img_urls = _gcs_upload_images(creds, ARGS.bucket)

    # ── Sheet ──
    gc = gspread.authorize(creds)
    if not ARGS.sheet_id:
        print("  [!] Cần --sheet-id (Service Account không tạo sheet mới được)")
        print("      Tạo sheet trên Drive, share cho SA email, rồi truyền ID")
        return

    sh = gc.open_by_key(ARGS.sheet_id)
    print(f"  [*] Sheet: {sh.title}")

    ws_name = PREFIX
    try:
        ws = sh.worksheet(ws_name)
        ws.clear()
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=ws_name, rows=100, cols=10)

    # ── Data ──
    products = json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    prompts = {}
    if PROMPT_CACHE.exists():
        prompts = json.loads(PROMPT_CACHE.read_text(encoding="utf-8"))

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

    print(f"  [*] Ghi {len(rows)} sản phẩm...")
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

    print(f"  [*] Done — https://docs.google.com/spreadsheets/d/{sh.id}")


# ═════════════════════════════════════════════════════════════════════════
#  MAIN
# ═════════════════════════════════════════════════════════════════════════

def _phase_done(phase: int) -> bool:
    if phase == 1:
        return PRODUCTS_FILE.exists() and SHOP_IDS_FILE.exists()
    if phase == 2:
        return GALLERIES_FILE.exists() and IMG_DIR.exists()
    if phase == 3:
        return CROP_DIR.exists() and any(CROP_DIR.glob("*.jpg"))
    if phase == 4:
        return False
    return False


async def run():
    phases = [ARGS.phase] if ARGS.phase else [1, 2, 3, 4]

    for p in phases:
        if not ARGS.force and _phase_done(p):
            print(f"\n  [skip] Phase {p} — output đã tồn tại (dùng --force để chạy lại)")
            continue
        if p == 1:
            await phase1(ARGS.keyword, ARGS.top)
        elif p == 2:
            await phase2()
        elif p == 3:
            phase3()
        elif p == 4:
            if not ARGS.sheet_id:
                print(f"\n  [skip] Phase 4 — không có --sheet-id")
                continue
            phase4()

    print(f"\n{'='*60}")
    print(f"  PIPELINE DONE — prefix={PREFIX}")
    if CROP_DIR.exists():
        count = len(list(CROP_DIR.glob("*.jpg")))
        print(f"  {count} ảnh đã crop → {CROP_DIR}")
    print(f"{'='*60}")


if __name__ == "__main__":
    phases = [ARGS.phase] if ARGS.phase else [1, 2, 3, 4]
    needs_browser = any(p in phases for p in [1, 2]
                        if ARGS.force or not _phase_done(p))
    if needs_browser:
        import nodriver as uc
        uc.loop().run_until_complete(run())
    else:
        asyncio.run(run())
