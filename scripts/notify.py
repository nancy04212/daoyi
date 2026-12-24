"""新故事上架通知：今天（台北）的故事在網站上出現後，推播給所有訂閱的裝置，每天只送一次。

需要 GitHub secret VAPID_PRIVATE_KEY；沒設定就略過，不會讓流程失敗。
"""
import hashlib, json, os, pathlib, sys, time, urllib.request, urllib.error

SITE = "https://meiri-daoyi.pages.dev"
ROOT = pathlib.Path(__file__).resolve().parent.parent
MARK = ROOT / "notify" / "last.txt"
PRIV = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
TOKEN = hashlib.sha256(("daoyi-notify:" + PRIV).encode()).hexdigest()
CONTACT = "mailto:noreply@meiri-daoyi.pages.dev"


def get(url, headers=None, tries=6):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "daoyi-notify", **(headers or {})})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:
            err = e
            time.sleep(2 * (i + 1))
    raise err


def delete_sub(endpoint):
    req = urllib.request.Request(f"{SITE}/api/push", method="DELETE", data=json.dumps({"endpoint": endpoint}).encode(),
                                 headers={"content-type": "application/json", "User-Agent": "daoyi-notify"})
    try:
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        print("  remove failed:", e)


def main():
    if not PRIV:
        print("VAPID_PRIVATE_KEY 未設定，略過通知"); return
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
    if MARK.exists() and MARK.read_text().strip() >= today:
        print("今天已通知過"); return
    # 等網站部署好、今天的故事真的看得到（最多約 8 分鐘）
    story = None
    for _ in range(16):
        idx = get(f"{SITE}/stories/index.json?t={int(time.time())}")
        story = next((x for x in idx if x.get("date") == today), None)
        if story: break
        time.sleep(30)
    if not story:
        print("網站上還沒有今天的故事，下次再試"); return

    subs = get(f"{SITE}/api/push?list=1", {"authorization": f"Bearer {TOKEN}"}).get("subs", [])
    print(f"今天：第 {story.get('no')} 則《{story.get('title')}》，訂閱 {len(subs)} 台裝置")

    from pywebpush import webpush, WebPushException
    payload = json.dumps({
        "title": f"每日道義・第 {story.get('no')} 則",
        "body": f"《{story.get('title', '')}》\n{story.get('hook', '')}".strip(),
        "url": f"./#{today}",
        "tag": f"story-{today}",
    }, ensure_ascii=False)
    sent = gone = 0
    for s in subs:
        try:
            webpush(s, payload, vapid_private_key=PRIV, vapid_claims={"sub": CONTACT}, ttl=12 * 3600, timeout=30)
            sent += 1
        except WebPushException as e:
            code = getattr(e.response, "status_code", None)
            if code in (404, 410):
                delete_sub(s["endpoint"]); gone += 1
            else:
                print("  push failed:", code, str(e)[:200])
    print(f"送出 {sent}，移除失效 {gone}")
    MARK.parent.mkdir(exist_ok=True)
    MARK.write_text(today + "\n")
    with open(os.environ.get("GITHUB_ENV", os.devnull), "a") as f:
        f.write("NOTIFIED=1\n")


if __name__ == "__main__":
    main()
