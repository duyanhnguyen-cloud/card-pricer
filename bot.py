import os
import re
import json
import csv
import time
import statistics
from datetime import datetime, timezone, timedelta
from urllib.parse import quote_plus, urljoin
import requests
from bs4 import BeautifulSoup

VN_TZ = timezone(timedelta(hours=7))
USD_TO_VND = float(os.getenv("USD_TO_VND", "26000"))
LIMIT_SOLD = int(os.getenv("LIMIT_SOLD", "10"))

SCRAPER_API_KEY = os.getenv("SCRAPER_API_KEY", "74f666259f23cf7631cd01326f5e2491").strip()


def load_queries(path="cards.txt"):
    if not os.path.exists(path):
        return ["donruss lionel messi"]
    with open(path, "r", encoding="utf-8") as f:
        return [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]


def scraper_get(target_url, render=True):
    params = {
        "api_key": SCRAPER_API_KEY,
        "url": target_url,
    }
    if render:
        params["render"] = "true"
    return requests.get("https://api.scraperapi.com/", params=params, timeout=90)


def parse_detail_sales(soup, base_url):
    sales = []
    seen = set()
    rows = soup.select("div#completed-auctions-used tbody tr, table.sales tbody tr, tr[id^=ebay-]")
    for r in rows:
        title_el = r.select_one("td.title a, a[href*='ebay.com']")
        title = title_el.get_text(" ", strip=True) if title_el else (
            r.select_one("td.title").get_text(" ", strip=True) if r.select_one("td.title") else ""
        )
        if len(title) < 4 or re.search(r"\b(PSA|BGS|SGC|CGC)\s*\d", title, re.IGNORECASE):
            continue
        price_el = r.select_one("td.numeric, td.price")
        price_text = price_el.get_text(" ", strip=True) if price_el else r.get_text(" ", strip=True)
        m_price = re.search(r"\$\s?([0-9][0-9,]*\.?[0-9]*)", price_text)
        if not m_price:
            continue
        price = float(m_price.group(1).replace(",", ""))
        if price <= 0:
            continue
        date_el = r.select_one("td.date")
        sold_date = date_el.get_text(" ", strip=True) if date_el else "eBay Sold"
        url = urljoin(base_url, title_el["href"]).split("?")[0] if title_el and title_el.has_attr("href") else ""
        key = url or f"{title}_{price}_{sold_date}"
        if key in seen:
            continue
        seen.add(key)
        sales.append({"title": title, "price_usd": price, "sold_date": sold_date, "url": url})
    return sales


def parse_search_results(soup, base_url):
    out = []
    rows = soup.select("table#games_table tbody tr, table.hoverable-rows tbody tr")
    for row in rows[:LIMIT_SOLD]:
        t_el = row.select_one("td.title a")
        p_el = row.select_one("td.used_price, td.price")
        if not t_el or not p_el:
            continue
        m_price = re.search(r"\$\s?([0-9][0-9,]*\.?[0-9]*)", p_el.get_text(" ", strip=True))
        if not m_price:
            continue
        price = float(m_price.group(1).replace(",", ""))
        if price > 0:
            out.append({
                "title": t_el.get_text(" ", strip=True),
                "price_usd": price,
                "sold_date": "SportsCardsPro",
                "url": urljoin(base_url, t_el["href"]),
            })
    return out


def fetch_scp_via_api(query):
    search_url = f"https://www.sportscardspro.com/search-products?q={quote_plus(query)}&type=prices"
    r = scraper_get(search_url, render=True)
    print(f"    - SCP search (render): HTTP {r.status_code}, len={len(r.text)}")
    if r.status_code != 200:
        return []

    soup = BeautifulSoup(r.text, "html.parser")

    # Nếu trang tự động chuyển thẳng vào trang chi tiết 1 thẻ
    detail = parse_detail_sales(soup, "https://www.sportscardspro.com")
    if detail:
        return detail[:LIMIT_SOLD]

    # Lấy trực tiếp giá thị trường từ bảng kết quả tìm kiếm (tiết kiệm tối đa credit!)
    # (Mỗi thẻ chỉ tốn 1 lần gọi render thay vì 2 lần)
    results = parse_search_results(soup, "https://www.sportscardspro.com")
    if results:
        return results[:LIMIT_SOLD]

    return []


def scrape_all(queries):
    results = {}
    for q in queries:
        print(f"\n[*] Đang cào dữ liệu: {q}")
        sales = []
        try:
            sales = fetch_scp_via_api(q)
        except Exception as e:
            print(f"    - Lỗi ScraperAPI: {e}")

        results[q.lower()] = sales
        print(f"    -> Lấy được {len(sales)} kết quả!")
        for idx, s in enumerate(sales[:5], 1):
            print(f"       #{idx}: ${s['price_usd']} | {s['sold_date']} | {s['title'][:65]}")
        time.sleep(1.5)
    return results


def calc_stats(sales):
    if not sales:
        return None
    prices = sorted(s["price_usd"] for s in sales)
    median_usd = statistics.median(prices)
    return {
        "count": len(prices),
        "median_usd": round(median_usd, 2),
        "mean_usd": round(statistics.mean(prices), 2),
        "low_usd": round(min(prices), 2),
        "high_usd": round(max(prices), 2),
        "median_vnd": round(median_usd * USD_TO_VND),
    }


def save_outputs(new_data, timestamp_str):
    merged = {}
    if os.path.exists("latest_prices.json"):
        try:
            with open("latest_prices.json", "r", encoding="utf-8") as f:
                old = json.load(f)
                if isinstance(old.get("data"), dict):
                    merged.update(old["data"])
        except Exception:
            pass
    for k, v in new_data.items():
        if v.get("last_sold"):
            merged[k] = v
    with open("latest_prices.json", "w", encoding="utf-8") as f:
        json.dump(
            {"updated_at": timestamp_str, "usd_to_vnd": USD_TO_VND, "data": merged},
            f,
            ensure_ascii=False,
            indent=2,
        )

    csv_exists = os.path.exists("price_history.csv")
    with open("price_history.csv", "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not csv_exists:
            writer.writerow(
                ["Thoi_Gian", "Ten_The", "So_Mau", "Trung_Vi_USD", "Trung_Vi_VND", "Thap_Nhat_USD", "Cao_Nhat_USD"]
            )
        for query, info in new_data.items():
            st = info["stats"]
            if st:
                writer.writerow(
                    [timestamp_str, query, st["count"], st["median_usd"], st["median_vnd"], st["low_usd"], st["high_usd"]]
                )


def main():
    now_vn = datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M")
    queries = load_queries()
    raw_results = scrape_all(queries)
    all_data = {q: {"stats": calc_stats(sales), "last_sold": sales} for q, sales in raw_results.items()}
    save_outputs(all_data, now_vn)
    print("\n[✓] Hoàn tất cập nhật dữ liệu!")


if __name__ == "__main__":
    main()