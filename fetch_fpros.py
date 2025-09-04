import asyncio, sys
from pathlib import Path
from playwright.async_api import async_playwright

# Base pages (ROS PPR) — matches the format you pasted
BASE = {
    "qb":  "https://www.fantasypros.com/nfl/projections/qb.php?week=ros&scoring=PPR",
    "rb":  "https://www.fantasypros.com/nfl/projections/rb.php?week=ros&scoring=PPR",
    "wr":  "https://www.fantasypros.com/nfl/projections/wr.php?week=ros&scoring=PPR",
    "te":  "https://www.fantasypros.com/nfl/projections/te.php?week=ros&scoring=PPR",
    "k":   "https://www.fantasypros.com/nfl/projections/k.php?week=ros&scoring=PPR",
    "dst": "https://www.fantasypros.com/nfl/projections/dst.php?week=ros&scoring=PPR",
}

OUT_DIR = Path("data/fpros")
OUT_DIR.mkdir(parents=True, exist_ok=True)

CSV_SELECTORS = [
    "a[href*='csv=1']",
    "text=CSV",
    "a.export.csv",
    "button:has-text('CSV')",
]

def looks_like_csv(txt: str) -> bool:
    # crude check: CSV header should include Player/DST and some commas
    if not txt: return False
    if txt.lstrip().startswith("<"):  # HTML => blocked/redirect
        return False
    head = txt.splitlines()[0].lower()
    return ("," in head) and ("player" in head or "dst" in head or "defense" in head or "team" in head)

async def fetch_direct_csv(context, url: str) -> str | None:
    # try direct request to ?csv=1
    csv_url = url + "&csv=1"
    resp = await context.request.get(csv_url,
                                     headers={"User-Agent": "Mozilla/5.0 FP-ROS-Fetch/1.0"})
    if resp.ok:
        txt = await resp.text()
        if looks_like_csv(txt):
            return txt
    return None

async def fetch_via_click(page, url: str) -> str | None:
    await page.goto(url, wait_until="domcontentloaded")
    await page.wait_for_timeout(1200)
    # try to click a CSV export link/button and capture the download
    for sel in CSV_SELECTORS:
        try:
            async with page.expect_download(timeout=15000) as dl_info:
                await page.click(sel, timeout=5000)
            dl = await dl_info.value
            return (await dl.create_read_stream()).read().decode("utf-8", errors="ignore")
        except Exception:
            continue
    return None

async def fetch_all(headless: bool = True):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=headless)
        context = await browser.new_context(accept_downloads=True,
                                            user_agent="Mozilla/5.0 FP-ROS-Fetch/1.0")
        page = await context.new_page()

        for key, base_url in BASE.items():
            print(f"→ {key.upper()}: {base_url}")
            out_path = OUT_DIR / f"ros_{key}.csv"

            # 1) Try direct ?csv=1
            txt = await fetch_direct_csv(context, base_url)

            # 2) Fallback: open page and click CSV
            if txt is None:
                txt = await fetch_via_click(page, base_url)

            if txt is None or not looks_like_csv(txt):
                print(f"[warn] Could not obtain CSV on {base_url}. Skipping.")
                continue

            out_path.write_text(txt, encoding="utf-8")
            print(f"   ✓ saved {out_path}")

            await page.wait_for_timeout(600)

        await context.close()
        await browser.close()

if __name__ == "__main__":
    # Run `python fetch_fpros.py show` to see the browser if needed
    headless = (len(sys.argv) == 1) or (sys.argv[1].lower() != "show")
    asyncio.run(fetch_all(headless=headless))
