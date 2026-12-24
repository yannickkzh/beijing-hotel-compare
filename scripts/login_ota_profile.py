"""
本机 OTA 账号扫码登录辅助脚本（仅限本机使用，严禁上传 .browser_profile/ 到 GitHub 或部署到公网）。

使用方式：
  1. 先安装 Playwright（仅首次需要）：
       pip install playwright
       playwright install chromium
  2. 运行本脚本，在弹出的浏览器窗口中手动扫码登录携程 / 美团 / 飞猪：
       python scripts/login_ota_profile.py
  3. 登录完成后回到终端按回车，Cookie 与本地登录态会自动保存在 .browser_profile/ 目录。
"""
import sys
from pathlib import Path

PROFILE_DIR = Path(__file__).resolve().parent.parent / ".browser_profile"

LOGIN_URLS = {
    "ctrip": "https://hotels.ctrip.com/",
    "meituan": "https://hotel.meituan.com/beijing/",
    "fliggy": "https://hotel.fliggy.com/",
}


def main() -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("未检测到 playwright，请先执行：")
        print("  pip install playwright")
        print("  playwright install chromium")
        sys.exit(1)

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"浏览器登录态将仅保存在本机：{PROFILE_DIR}")
    print("正在打开携程 / 美团 / 飞猪三个标签页，请手动扫码登录...")

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=False,
            viewport={"width": 1280, "height": 800},
        )
        pages = context.pages
        first_page = pages[0] if pages else context.new_page()
        first_page.goto(LOGIN_URLS["ctrip"], wait_until="domcontentloaded")

        for name in ("meituan", "fliggy"):
            page = context.new_page()
            page.goto(LOGIN_URLS[name], wait_until="domcontentloaded")

        input("\n>>> 在弹出窗口中完成携程/美团/飞猪扫码登录后，请按【回车键】保存登录态并退出... ")
        context.close()

    print("登录态已安全保存到本机 .browser_profile/（已被 .gitignore 忽略，不会提交到 GitHub）。")


if __name__ == "__main__":
    main()
