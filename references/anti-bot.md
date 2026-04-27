# Anti-bot & Stealth

## Stealth JS injection

`scripts/stealth_scripts.js` is injected via CDP (`Page.addScriptToEvaluateOnNewDocument`) before any page JS runs.

Overrides:
1. `navigator.webdriver` → `undefined` (Proxy fallback if non-configurable)
2. `navigator.plugins` → 5 fake PDF plugins (matching real Chrome)
3. `navigator.languages` → `['vi-VN', 'vi', 'en-US', 'en']`
4. `window.chrome` → full chrome.app/runtime object
5. Permissions API → `'prompt'` instead of `'denied'` for notifications
6. WebGL vendor/renderer → Intel (hides "Google SwiftShader" headless signal)
7. iframe `contentWindow.navigator.webdriver` patching
8. Error stack filtering → removes nodriver/puppeteer/selenium paths
9. `window.cdc_*` artifacts cleanup (chromedriver leftovers)

## SPC_* cookies

Shopee requires session cookies set by loading the homepage:

| Cookie | Function |
|--------|----------|
| `SPC_EC` | Main session (encrypted) |
| `SPC_F` | Device fingerprint |
| `SPC_T_ID` / `SPC_T_IV` | API call tokens |
| `SPC_R_T_ID` / `SPC_R_T_IV` | Refresh tokens |
| `SPC_SI` | Session ID |
| `SPC_SC_TK` | CSRF security token |

Pipeline refreshes cookies every 5 products by reloading `shopee.vn` homepage.

## Warmup sequence

1. Load `shopee.vn` homepage (7s wait)
2. Scroll naturally (3 scrolls, 1.2s apart)
3. Load category page `shopee.vn/Thời-Trang-Nữ-cat.11036481` (5s wait)
4. Scroll naturally (2 scrolls)

This establishes cookies + browsing fingerprint before scraping product pages.

## Auto-recovery

If Shopee redirects to `/buyer/login` or `/verify`:
1. Stop browser → delete anon profile → create fresh
2. Re-inject stealth JS → full warmup
3. Retry the failed product
4. If still redirected → fallback to affiliate thumbnail

## Rate limits

- 3-5s delay between product pages (do not reduce)
- No parallel tabs
- Anon profile recreated each pipeline run
- Cookie refresh every 5 products
- If repeatedly blocked: wait 15-30 minutes, then retry
