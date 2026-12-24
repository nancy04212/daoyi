"""發布日（從 2026-12-03 起每三天）早上 7:40 後，若今天的故事還沒進 stories/，
開一個 GitHub issue 提醒（GitHub 會寄信給 repo 擁有者）。上架後自動關閉。"""
import datetime as dt, json, os, pathlib, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
today = now.date()
k = (today - dt.date(2026, 12, 3)).days
TOKEN, REPO = os.environ.get("GH_TOKEN"), os.environ.get("REPO")
LABEL = "上架檢查"

def api(method, path, body=None):
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read() or "null")

if not (TOKEN and REPO):
    raise SystemExit("no token")
opened = [i for i in api("GET", f"/issues?state=open&labels={LABEL}&per_page=20") if "pull_request" not in i]
have = (ROOT / "stories" / f"{today}.json").exists()

for i in opened:  # 已上架的日期就關掉提醒
    d = i["title"].split("｜")[-1].strip()
    if (ROOT / "stories" / f"{d}.json").exists():
        api("PATCH", f"/issues/{i['number']}", {"state": "closed"})
        api("POST", f"/issues/{i['number']}/comments", {"body": "已上架，自動關閉。"})
        print("closed", d)

if k >= 0 and k % 3 == 0 and not have and (now.hour, now.minute) >= (7, 40):
    title = f"⚠️ 今天的故事還沒上架｜{today}"
    if not any(i["title"] == title for i in opened):
        api("POST", "/issues", {"title": title, "labels": [LABEL], "body":
            f"{today} 是發布日，但到台北時間 {now:%H:%M} 故事還沒出現在 App。\n\n"
            "可能原因：每日撰寫沒有把故事放進暫存表，或 GitHub 排程沒有執行。\n"
            "可以到 Actions › 從暫存表發布新故事 › Run workflow 手動補發；上架後這則會自動關閉。"})
        print("opened", title)
else:
    print("ok", today, "publish-day" if k % 3 == 0 else "non-publish", "have" if have else "missing")
