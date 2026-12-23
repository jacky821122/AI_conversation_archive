"""開發輔助：用 headless Chromium 對跑著的 web 介面截圖（含手機/桌面、互動、捲動）。

不需要 GUI / X server——Playwright 的 Chromium 是離屏渲染，直接輸出 PNG。
給 AI 協作者「看見」版面用：跑完後讀 out/shots/*.png 即可檢視 RWD、sticky、摺疊等。

前置（見 docs/dev-visual-testing.md）：
    pip install -r requirements-dev.txt
    # 瀏覽器第一次執行時自動下載到本專案的 venv 裡，不必手動 playwright install
    # Linux 若缺系統函式庫，執行時會印出要跑的 sudo 指令

用法（先確保 web 已啟動，例如 `python -m ai_archive.cli web`）：
    python scripts/shoot.py                       # 預設打 http://127.0.0.1:8765
    python scripts/shoot.py --base-url http://127.0.0.1:2448
    python scripts/shoot.py --only mobile         # 只跑手機情境
    python scripts/shoot.py --conv 'claude:xxxx'  # 對話頁指定某段（預設取最近一段）

下載不了時會自動改用本機現成的 Chromium；要指定某一顆就設 PLAYWRIGHT_CHROMIUM=<執行檔>。

輸出： out/shots/<scenario>.png （out/ 已 gitignore——截圖含真實對話，絕不上 public repo）。
"""

from __future__ import annotations

import argparse
import os
import sys

from pw_browser import Unavailable, chromium

# iPhone 13/14 邏輯解析度（直式）；桌面用一般寬螢幕。
MOBILE = {"width": 390, "height": 844}
DESKTOP = {"width": 1280, "height": 900}

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(_ROOT, "out", "shots")


def _save_path(name: str) -> str:
    return os.path.join(OUT_DIR, f"{name}.png")


def run(base_url: str, only: str | None, conv: str | None = None) -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    saved: list[str] = []

    with chromium() as browser:
        # ---- 桌面情境 ----
        if only in (None, "desktop"):
            page = browser.new_page(viewport=DESKTOP)
            page.goto(base_url, wait_until="networkidle")
            page.screenshot(path=_save_path("desktop-home"), full_page=True)
            saved.append("desktop-home")

            # 時間軸切到 token（點撥桿開關）後再截一次
            toggle = page.get_by_role("switch")
            if toggle.count():
                toggle.first.click()
                page.wait_for_timeout(300)
                page.screenshot(path=_save_path("desktop-home-tokens"), full_page=True)
                saved.append("desktop-home-tokens")
            page.close()

        # ---- 手機情境 ----
        if only in (None, "mobile"):
            page = browser.new_page(viewport=MOBILE, is_mobile=True,
                                    has_touch=True, device_scale_factor=2)
            page.goto(base_url, wait_until="networkidle")
            # 視窗內截圖（看底部分頁列是否固定、不遮內容）
            page.screenshot(path=_save_path("mobile-home"))
            saved.append("mobile-home")
            # 整頁截圖（看時間軸清單全貌）
            page.screenshot(path=_save_path("mobile-home-full"), full_page=True)
            saved.append("mobile-home-full")

            # 捲動後截圖：驗證時間軸 sticky 標題凍結 + 底部列仍在。
            # 捲到「思緒的時間軸」標題貼齊頂部後再多捲一點，讓月份清單滑進它下方，
            # 才看得出標題凍結（而非整段一起捲走）。
            page.evaluate(
                """() => {
                    const h = [...document.querySelectorAll('h2')]
                        .find(e => e.textContent.includes('思緒的時間軸'));
                    if (h) {
                        const top = h.getBoundingClientRect().top + window.scrollY;
                        window.scrollTo(0, top + 30);
                    }
                }"""
            )
            page.wait_for_timeout(300)
            page.screenshot(path=_save_path("mobile-scrolled"))
            saved.append("mobile-scrolled")

            # 年份摺疊：點「2026」標題收合後截圖（驗證可收合；預設展開）。
            page.evaluate("window.scrollTo(0, 0)")
            year = page.get_by_role("button", name="2026")
            if year.count():
                year.first.click()
                page.wait_for_timeout(300)
                page.screenshot(path=_save_path("mobile-year-collapsed"))
                saved.append("mobile-year-collapsed")

            # 計畫 tab（底部分頁列導覽）
            page.goto(base_url.rstrip("/") + "/plan", wait_until="networkidle")
            page.screenshot(path=_save_path("mobile-plan"))
            saved.append("mobile-plan")
            page.close()

        # ---- 對話頁（訊息泡泡：時刻、日期分隔線、長訊息摺疊）----
        # 沒指定 --conv 就在頁內問 API 拿最近一段；截圖含真實對話，只落在 out/。
        wants = [("desktop", DESKTOP, False), ("mobile", MOBILE, True)]
        for label, viewport, mobile in wants:
            if only not in (None, label):
                continue
            page = browser.new_page(
                viewport=viewport,
                **({"is_mobile": True, "has_touch": True,
                    "device_scale_factor": 2} if mobile else {}),
            )
            page.goto(base_url, wait_until="networkidle")
            cid = conv or page.evaluate(
                """async () => {
                    const r = await fetch('/api/conversations?limit=1&order=recent');
                    const j = await r.json();
                    return j.items?.[0]?.id ?? null;
                }"""
            )
            if cid:
                page.goto(f"{base_url.rstrip('/')}/c/{cid}",
                          wait_until="networkidle")
                page.wait_for_timeout(400)
                name = f"{label}-conversation"
                page.screenshot(path=_save_path(name))
                saved.append(name)
            else:
                print(f"（跳過 {label}-conversation：語料庫沒有對話）")
            page.close()

    print("已輸出：")
    for name in saved:
        print(f"  {_save_path(name)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="對跑著的 web 介面截圖（headless）")
    ap.add_argument("--base-url", default="http://127.0.0.1:8765",
                    help="web 介面位址（預設開發用 8765；systemd 常駐為 2448）")
    ap.add_argument("--only", choices=["mobile", "desktop"],
                    help="只跑某一種版型（預設兩種都跑）")
    ap.add_argument("--conv", help="對話頁要截哪一段（conv id）；預設取最近一段")
    args = ap.parse_args()
    try:
        run(args.base_url, args.only, args.conv)
    except Unavailable as e:
        sys.exit(f"沒有可用的瀏覽器：{e}")


if __name__ == "__main__":
    main()
