import os, json, urllib.parse, requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from google import genai

DISCORD_WEBHOOK = os.environ["DISCORD_WEBHOOK"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
SEEN_FILE = "seen_items.json"

client = genai.Client(api_key=GEMINI_API_KEY)

YAHOO_DIRECT_BASE = "https://" + "auctions.yahoo.co.jp"
MERCARI_DIRECT_BASE = "https://" + "jp." + "mercari.com"

FIGURES = [
    {
        "name": "S.H.MonsterArts Godzilla Earth (ゴジラ・アース)",
        "query": "S.H ゴジラ アース",
    },
    {
        "name": "S.H.MonsterArts Godzilla (2017) First Production Limited Edition (ゴジラ 2017 初回生産限定版)",
        "query": "S.H ゴジラ 2017 初回生産限定版",
    },
]

raw_seen = set(json.load(open(SEEN_FILE))) if os.path.exists(SEEN_FILE) else set()

# Migrate legacy URL-only entries to Figure 1 so old Godzilla Earth items don't re-trigger,
# while allowing Figure 2 (and any future figures) to evaluate all listings fresh.
seen = set()
for entry in raw_seen:
    if " | " in entry:
        seen.add(entry)
    else:
        seen.add(f"{FIGURES[0]['name']} | {entry}")

new_findings = []

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    context = browser.new_context(
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        locale="ja-JP"
    )
    page = context.new_page()

    for fig in FIGURES:
        encoded_query = urllib.parse.quote(fig["query"])
        targets = [
            (
                "Yahoo Auctions JP (Direct)",
                YAHOO_DIRECT_BASE + "/search/search?p=" + encoded_query + "&exflg=1&b=1&n=50&s1=new&o1=d",
            ),
            (
                "Mercari JP (Direct)",
                MERCARI_DIRECT_BASE + "/search?keyword=" + encoded_query + "&status=on_sale&sort=created_time&order=desc",
            ),
        ]

        for source_name, url in targets:
            try:
                response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(5000)
                for _ in range(4):
                    page.evaluate("window.scrollBy(0, 2500)")
                    page.wait_for_timeout(2000)

                status = response.status if response else "No status"
                title = page.title()
                print(f"[{fig['query']}] {source_name} -> HTTP {status} | Title: {title}")

                soup = BeautifulSoup(page.content(), "html.parser")
                found_count = 0
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if any(k in href for k in ["/jp/auction/", "/item/", "/shops/product/"]):
                        if href.startswith("http"):
                            full_link = href
                        elif "yahoo.co.jp" in url:
                            full_link = YAHOO_DIRECT_BASE + href
                        else:
                            full_link = MERCARI_DIRECT_BASE + href

                        item_id = full_link.split("?")[0]
                        seen_key = f"{fig['name']} | {item_id}"
                        text = " ".join(a.get_text(" ", strip=True).split())
                        if len(text) > 8 and seen_key not in seen:
                            seen.add(seen_key)
                            new_findings.append({
                                "target_figure": fig["name"],
                                "source": source_name,
                                "title": text,
                                "url": item_id,
                            })
                            found_count += 1
                            print(f"  -> [{source_name}] {text} | {item_id}")
                print(f"[{fig['query']}] {source_name}: found {found_count} new items.")
            except Exception as e:
                print(f"Error fetching {source_name} for {fig['query']}: {e}")

    browser.close()

print(f"Total new items to check with AI: {len(new_findings)}")

if new_findings:
    prompt = f"""
    You are a figure collector assistant. Review these newly found listings. Each listing includes a `target_figure` field indicating which figure search it came from. Evaluate each listing strictly against the rules for its `target_figure`:

    IMPORTANT GENERAL RULE:
    - BUNDLES / SETS ARE VALID: If a listing is a multi-figure bundle or set (e.g., using "&", "セット", or "まとめ") that INCLUDES the genuine `target_figure` alongside another figure, ACCEPT IT.

    1. For `target_figure`: "S.H.MonsterArts Godzilla Earth (ゴジラ・アース)"
       - ACCEPT: Genuine S.H.MonsterArts Godzilla Earth figures (including bundles/sets that contain Godzilla Earth) regardless of condition (new/unopened, opened, used/中古, or missing minor accessories like the mini Godzilla Filius).
       - REJECT: Already-sold items (SOLD / 売り切れ), empty boxes only (空箱のみ / 外箱のみ), instruction manuals/pamphlets only (説明書のみ / 冊子のみ), non-S.H.MonsterArts lines (like Sofubi / ソフビ, Ichiban Kuji / 一番くじ, or Movie Monster Series / ムービーモンスターシリーズ), or listings that do NOT include Godzilla Earth at all (like standalone Shin Godzilla, Godzilla Ultima, or Godzilla Minus One).

    2. For `target_figure`: "S.H.MonsterArts Godzilla (2017) First Production Limited Edition (ゴジラ 2017 初回生産限定版)"
       - ACCEPT: Genuine S.H.MonsterArts Godzilla (2017) -First Production Limited Edition- (ゴジラ（2017）-初回生産限定版- / 怪獣惑星, including bundles/sets that contain it) regardless of condition (new/unopened, opened, or used/中古).
       - REJECT: Already-sold items (SOLD / 売り切れ), empty boxes only (空箱のみ / 外箱のみ), instruction manuals/pamphlets only (説明書のみ / 冊子のみ), bonus collectible cards sold ALONE without the Godzilla figure (カードのみ / 特典のみ), non-S.H.MonsterArts lines (Sofubi, Ichiban Kuji, Movie Monster Series), or listings that do NOT include the 2017 First Production Limited Edition Godzilla (such as standalone 2011 First Production Limited Edition, Shin Godzilla, or Minus One).

    Listings to inspect:
    {json.dumps(new_findings, ensure_ascii=False)}

    If NONE are valid matches, reply ONLY with: NONE
    If one or more ARE valid matches, group or label them clearly by which figure they match, and format a clean Discord message with the Target Figure, Source, English + Japanese title, Price (if visible), and clickable URL.
    """
import time
    ai_reply = "NONE"
    models_to_try = [
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-3.5-flash-lite",
    ]
    for idx, model_name in enumerate(models_to_try):
        try:
            ai_reply = client.models.generate_content(model=model_name, contents=prompt).text.strip()
            print(f"AI Decision ({model_name}): {ai_reply}")
            break
        except Exception as e:
            print(f"Attempt {idx + 1} ({model_name}) failed ({e}), retrying in 15s...")
            time.sleep(15)
    else:
        raise RuntimeError("All Gemini attempts failed; aborting without updating seen_items.json")    if ai_reply != "NONE":
        message = f"🚨 **Figure Alert!**\n{ai_reply}"
        for i in range(0, len(message), 1900):
            requests.post(DISCORD_WEBHOOK, json={"content": message[i:i+1900]})
        print("Sent alert to Discord!")

with open(SEEN_FILE, "w") as f:
    json.dump(list(seen), f)
