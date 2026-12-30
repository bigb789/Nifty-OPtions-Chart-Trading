import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests
from playwright.sync_api import sync_playwright


@pytest.mark.e2e
def test_streamlit_dashboard_csv_upload(tmp_path):
    app_path = Path(__file__).resolve().parents[1] / "app.py"
    csv_path = tmp_path / "sample_trades.csv"
    csv_path.write_text(
        "date,symbol,side,entry_price,exit_price,quantity,exit_reason\n"
        "2026-01-05 09:30,NIFTY26JAN25000CE,BUY,100,120,65,Target\n"
        "2026-01-05 10:00,NIFTY26JAN25000CE,BUY,120,110,65,Stop Loss\n",
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", str(app_path),
         "--server.headless=true", "--server.port=8501",
         "--browser.gatherUsageStats=false"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    try:
        ready = False
        for _ in range(60):
            if process.poll() is not None:
                pytest.fail("Streamlit process exited before becoming ready.")
            try:
                if requests.get("http://127.0.0.1:8501/_stcore/health", timeout=1).ok:
                    ready = True
                    break
            except requests.RequestException:
                time.sleep(1)
        assert ready, "Streamlit did not become ready within 60 seconds."

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.goto("http://127.0.0.1:8501", wait_until="domcontentloaded")
            page.locator('input[type="file"]').set_input_files(str(csv_path))
            page.get_by_text("Performance overview", exact=True).wait_for(timeout=30000)
            page.get_by_text("Total trades", exact=True).wait_for(timeout=10000)
            page.get_by_text("Trade log", exact=True).wait_for(timeout=10000)
            browser.close()
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
