"""Generate natural narration (zh-TW neural voice) for each story.

Runs on GitHub Actions (needs internet). For every stories/YYYY-MM-DD.json it
writes audio/YYYY-MM-DD.mp3 and audio/YYYY-MM-DD.json (segment start times, so
the app can highlight the paragraph being read). Skips stories whose narration
text has not changed.
"""
import array, asyncio, base64, hashlib, json, os, pathlib, re, subprocess, sys, tempfile, time, urllib.request, urllib.error

ROOT = pathlib.Path(__file__).resolve().parent.parent
GAP = 0.7  # seconds of silence between paragraphs

# --- voice provider: Gemini (most natural) > OpenAI > Edge (free fallback) ---
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
GEMINI_MODELS = [m for m in [os.environ.get("GEMINI_TTS_MODEL", "").strip(), "gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"] if m]
GEMINI_VOICE = os.environ.get("GEMINI_VOICE", "Sulafat").strip() or "Sulafat"
OPENAI_MODEL = os.environ.get("OPENAI_TTS_MODEL", "gpt-4o-mini-tts").strip()
OPENAI_VOICE = os.environ.get("OPENAI_VOICE", "marin").strip()
# OpenAI 有獨立的 instructions 欄位，不會被唸出來
STYLE = ("用台灣口音的華語朗讀，語氣溫暖、真誠、自然，像說書人和好朋友分享一段故事；"
         "句子之間有適當停頓，講到道理時放慢、篤定。不要像播報新聞，也不要過度誇張。")
# Gemini 的指示和要唸的文字在同一段裡：只用一行簡短的語氣提示，不用「你是…」的角色設定，
# 否則模型偶爾會把設定也唸出來（2026-12-18 回報）
GEMINI_CUE = "用溫暖、從容的說書語氣，以台灣口音的華語朗讀下面的文字："
PROMPT_VER = "p3"  # 改了提示詞或對齊方式就改這裡，讓舊音檔重做
PROVIDER = "gemini" if GEMINI_KEY else "openai" if OPENAI_KEY else "edge"
VOICE = {"gemini": f"gemini:{GEMINI_VOICE}", "openai": f"openai:{OPENAI_MODEL}:{OPENAI_VOICE}", "edge": "zh-TW-HsiaoChenNeural"}[PROVIDER]
RATE = "-6%"
CHUNK = int(os.environ.get("TTS_CHUNK", "2400"))  # characters per request：每個請求是一次獨立生成，聲音會略有不同，所以切得越少越一致
SEC_PER_CHAR = 0.24  # 以往音檔的平均語速，用來判斷多唸或被截斷
_gemini_model = None

pron = {k: v for k, v in json.loads((ROOT / "scripts/pronounce.json").read_text("utf-8")).items() if not k.startswith("_") and k != v}
keys = sorted(pron, key=len, reverse=True)

def speakable(t):
    t = str(t)
    for k in keys:
        t = t.replace(k, pron[k])
    t = re.sub(r"[「」『』〖〗]", "", t)
    t = t.replace("——", "，").replace("…", "，").replace("vs.", "和")
    return t.strip()

def paras(x):
    return [p.strip() for p in (x if isinstance(x, list) else str(x or "").split("\n")) if str(p).strip()]

def segments(s):
    seg = [("", f"{s.get('title','')}。")]
    if s.get("source"):
        seg.append(("", "出自" + re.sub(r"[《》〈〉（）()・]", " ", s["source"]).strip() + "。"))
    if s.get("hook"):
        seg.append(("hook", s["hook"]))
    if s.get("people"):
        seg.append(("", "先認識這段經文裡的人物。" + "".join(f"{x.get('name','')}：{x.get('desc','')}" for x in s["people"])))
    for i, p in enumerate(paras(s.get("story"))):
        seg.append((f"story-{i}", p))
    if s.get("verses"):
        seg.append(("", "接下來，我們一句一句來看。"))
        for vi, v in enumerate(s["verses"]):
            seg.append((f"verse-{vi}", (v.get("label", "") + "。" if v.get("label") else "") + "".join(v.get("lines", []))))
            for ni, n in enumerate(v.get("notes", [])):
                parts = "".join(f"{x.get('w','')}，{x.get('m','')}。" for x in n.get("parts", []))
                quotes = "".join(f"{q.get('src','')}：{q.get('text','')}。" + (f"意思是：{q['mean']}" if q.get("mean") else "") for q in n.get("quotes", []))
                seg.append((f"note-{vi}-{ni}", n.get("term", "") + "。" + (("白話來說：" + n["plain"]) if n.get("plain") else "") + parts + quotes + "".join(paras(n.get("text")))))
    for i, x in enumerate(s.get("xin") or []):
        seg.append((f"xin-{i}", ("人心看・佛心看。" if i == 0 else "") + (x.get("phrase", "") + "。" if x.get("phrase") else "") + "用人心看：" + x.get("ren", "") + "用佛心看：" + x.get("fo", "")))
    if s.get("yiguandao"):
        seg.append(("dao", "與道的連結。" + "".join(paras(s["yiguandao"]))))
    m = s.get("modern") or {}
    if m:
        seg.append(("", "這段話，放到今天怎麼看？"))
        for k, label in (("plain", "白話來說，"), ("why", ""), ("gap", "")):
            if m.get(k):
                seg.append((f"modern-{k}", label + "".join(paras(m[k]))))
    if s.get("scenarios"):
        seg.append(("", "用在生活裡，可以這樣做。"))
        for i, x in enumerate(s["scenarios"]):
            seg.append((f"sc-{i}", f"{x.get('situation','')}。以前可能會{x.get('before','')}換個做法：{x.get('after','')}" + (f"當下對自己說：{x['line']}" if x.get("line") else "")))
    if s.get("examples"):
        seg.append(("", "再看看生活裡的例子。"))
        for i, x in enumerate(s["examples"]):
            seg.append((f"ex-{i}", x.get("title", "") + "。" + "".join(paras(x.get("text")))))
    if s.get("reflection"):
        seg.append(("take-r", "今天的省思。" + "".join(paras(s["reflection"]))))
    if s.get("practice"):
        seg.append(("take-p", "今天的功課。" + "".join(paras(s["practice"]))))
    return seg

def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return float(out.strip() or 0)

def clean_pcm(raw, sr=24000):
    """Gemini 每段音檔的結尾（偶爾開頭）會多一小段爆音（約 0.2 秒、破音到滿格），
    接段時聽起來像斷訊。把邊緣這種「靜音隔開的短促爆音」切掉，再統一音量、淡入淡出。"""
    a = array.array("h"); a.frombytes(raw[: len(raw) // 2 * 2])
    f = sr // 100  # 10ms
    n = len(a) // f
    if n < 20:
        return raw
    pk = [max(abs(v) for v in a[i * f:(i + 1) * f]) for i in range(n)]
    quiet = lambda i: pk[i] < 600  # 約 -35 dB
    def runs():
        out, i = [], 0
        while i < n:
            j = i
            while j < n and quiet(j) == quiet(i): j += 1
            out.append((quiet(i), i, j)); i = j
        return out
    lo, hi = 0, n
    for _ in range(2):  # 結尾
        r = [x for x in runs() if x[1] < hi and x[2] <= hi]
        while r and r[-1][0]: r.pop()
        if len(r) >= 2 and r[-2][0] and r[-2][2] - r[-2][1] >= 15 and r[-1][2] - r[-1][1] <= 40 and max(pk[r[-1][1]:r[-1][2]]) > 29000:
            hi = r[-2][1] + 5
        else:
            break
    r = runs()  # 開頭
    while r and r[0][0]: r.pop(0)
    if len(r) >= 2 and r[1][0] and r[1][2] - r[1][1] >= 15 and r[0][2] - r[0][1] <= 40 and max(pk[r[0][1]:r[0][2]]) > 29000:
        lo = max(0, r[1][2] - 5)
    a = a[lo * f:hi * f]
    # 統一音量：以說話部分的 RMS 對齊到約 -20 dBFS，避免段與段之間忽大忽小
    loud = [v for v in a[::4] if abs(v) > 600]
    if loud:
        rms = (sum(v * v for v in loud) / len(loud)) ** 0.5
        g = min(3.0, 3277 / rms) if rms else 1.0
        a = array.array("h", (max(-32767, min(32767, int(v * g))) for v in a))
    fade = sr // 50  # 20ms
    for i in range(min(fade, len(a) // 2)):
        a[i] = int(a[i] * i / fade); a[-1 - i] = int(a[-1 - i] * i / fade)
    return a.tobytes()

def silences(path):
    """回傳音檔裡每段停頓：(中點秒數, 長度秒數)。"""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "silencedetect=noise=-38dB:d=0.25", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    st = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)]
    return [((a + b) / 2, b - a) for a, b in zip(st, en)]

def align(chunk, d, pauses):
    """把一個請求的音檔切回各段：先照字數估算段落交界，再對到附近最明顯（最長）的停頓。
    段落之間空一行，朗讀時的停頓通常比句中停頓長。"""
    lens = [max(1, len(speakable(x))) for _, x in chunk]
    total = sum(lens); est, acc = [], 0
    for n in lens[:-1]:
        acc += n; est.append(d * acc / total)
    cuts, lo = [], 0.0
    for i, e in enumerate(est):
        hi = est[i + 1] if i + 1 < len(est) else d
        win = max(4.0, d * 0.12)
        cand = [(p, ln) for p, ln in pauses if lo < p < hi + win * 0.5 and abs(p - e) <= win]
        c = min(cand, key=lambda x: abs(x[0] - e) / win - x[1])[0] if cand else max(lo, e)
        cuts.append(c); lo = c + 0.2
    return [0.0] + cuts + [d]

def _post(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()

_auth_mode = [0]
_dead = set()
def _gemini_auth():
    # AI Studio keys go in x-goog-api-key; some newer key types need a Bearer header
    return {"x-goog-api-key": GEMINI_KEY} if _auth_mode[0] == 0 else {"Authorization": f"Bearer {GEMINI_KEY}"}

def gemini_synth(text, path):
    global _gemini_model
    models = ([_gemini_model] if _gemini_model else []) + [m for m in GEMINI_MODELS if m != _gemini_model and m not in _dead]
    last = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {"contents": [{"parts": [{"text": GEMINI_CUE + "\n" + text}]}],
                "generationConfig": {"responseModalities": ["AUDIO"],
                                     "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": GEMINI_VOICE}}}}}
        for attempt in range(6):
            try:
                data = json.loads(_post(url, body, _gemini_auth()))
                part = next(p for p in data["candidates"][0]["content"]["parts"] if "inlineData" in p)
                pcm = path.with_suffix(".pcm"); pcm.write_bytes(clean_pcm(base64.b64decode(part["inlineData"]["data"])))
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", str(pcm), str(path)], check=True)
                _gemini_model = model
                time.sleep(float(os.environ.get("GEMINI_PACE", "21")))
                return
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="ignore"); last = f"{model}: {e.code} {msg[:1500]}"
                if e.code == 429 and ("quota" in msg.lower()) and ("per day" in msg.lower() or "limit: 0" in msg.lower() or attempt >= 1):
                    print(f"  {model}: quota exhausted -> trying next model"); print("   ", re.sub(r"\s+", " ", msg)[:600])
                    _dead.add(model)
                    if _gemini_model == model: _gemini_model = None
                    break
                if e.code == 401 and _auth_mode[0] < 1:
                    _auth_mode[0] += 1; print("  switching auth header"); continue
                if e.code in (404, 400) and ("not found" in msg.lower() or "not supported" in msg.lower() or e.code == 404):
                    print("  model unavailable:", model); break
                wait = 20 * (attempt + 1) if e.code == 429 else 5
                print(f"  {e.code}, retry in {wait}s"); time.sleep(wait)
            except Exception as e:
                last = f"{model}: {e}"; print("  retry", e); time.sleep(5)
    raise RuntimeError("Gemini TTS failed: " + str(last))

def openai_synth(text, path):
    body = {"model": OPENAI_MODEL, "voice": OPENAI_VOICE, "input": text, "instructions": STYLE, "response_format": "mp3"}
    for attempt in range(5):
        try:
            path.write_bytes(_post("https://api.openai.com/v1/audio/speech", body, {"Authorization": f"Bearer {OPENAI_KEY}"}))
            return
        except urllib.error.HTTPError as e:
            print("  openai", e.code, e.read()[:200]); time.sleep(10 * (attempt + 1))
    raise RuntimeError("OpenAI TTS failed")

async def synth(text, path):
    spoken = speakable(text)
    if PROVIDER == "gemini":
        return await asyncio.to_thread(gemini_synth, spoken, path)
    if PROVIDER == "openai":
        return await asyncio.to_thread(openai_synth, spoken, path)
    import edge_tts
    for attempt in range(3):
        try:
            await edge_tts.Communicate(spoken, VOICE, rate=RATE).save(str(path))
            if path.stat().st_size > 0:
                return
        except Exception as e:
            print("  retry", attempt + 1, e)
            await asyncio.sleep(3)
    raise RuntimeError("TTS failed: " + text[:30])

async def build(story_path, kind="story"):
    s = json.loads(story_path.read_text("utf-8"))
    date = s["date"]
    if kind == "story":
        seg = segments(s)
        out_base = ROOT / "audio" / date
    else:
        script = (s.get("talk") or {}).get("script")
        if not script:
            return False
        seg = [("", p) for p in paras(script)]
        out_base = ROOT / "audio" / f"{date}-talk"
    digest = hashlib.sha1((VOICE + RATE + PROMPT_VER + json.dumps(seg, ensure_ascii=False) + json.dumps(pron, ensure_ascii=False)).encode()).hexdigest()[:12]
    meta_path = out_base.with_suffix(".json")
    if meta_path.exists() and json.loads(meta_path.read_text("utf-8")).get("hash") == digest and out_base.with_suffix(".mp3").exists():
        return False
    print(f"narrating {date} ({kind}) with {VOICE}: {len(seg)} segments")
    with tempfile.TemporaryDirectory() as td:
        td = pathlib.Path(td)
        silence = td / "gap.mp3"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", str(GAP), "-c:a", "libmp3lame", "-b:a", "48k", str(silence)], check=True)
        files, marks, t = [], [], 0.0
        if PROVIDER != "edge":
            # few large requests (free tier ~10 requests/day): group segments into chunks,
            # then spread each chunk's duration over its segments by text length
            chunks, cur, size = [], [], 0
            for key, text in seg:
                if cur and size + len(text) > CHUNK:
                    chunks.append(cur); cur, size = [], 0
                cur.append((key, text)); size += len(text)
            if cur: chunks.append(cur)
            print(f"  {len(chunks)} requests")
            async def make(c, chunk, tag=""):
                f = td / f"c{c:02d}{tag}.mp3"
                await synth("\n\n".join(x for _, x in chunk), f)
                raw = td / f"c{c:02d}{tag}r.mp3"
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-ar", "24000", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "48k", str(raw)], check=True)
                return raw, duration(raw)
            try:
                made, used = [], set()
                for c, chunk in enumerate(chunks):
                    made.append(await make(c, chunk)); used.add(_gemini_model)
                # 同一則故事必須同一個模型唸完，否則聲音會換人；中途換模型就保留舊音檔，下次再做
                if PROVIDER == "gemini" and len(used) > 1:
                    raise RuntimeError(f"model changed mid-story: {used}")
                for c, chunk in enumerate(chunks):
                    n = sum(len(speakable(x)) for _, x in chunk); d = made[c][1]; exp = n * SEC_PER_CHAR
                    if (d > exp * 1.35 and d - exp > 6) or d < exp * 0.55:
                        # 多唸了東西（例如語氣提示）或被截斷：重做一次，取最接近預期長度的
                        print(f"  chunk {c}: {d:.1f}s vs ~{exp:.1f}s expected, redoing once")
                        again = await make(c, chunk, "b")
                        if abs(again[1] - exp) < abs(d - exp): made[c] = again
                        if abs(made[c][1] - exp) > exp * 0.45:
                            raise RuntimeError(f"chunk {c} length still off ({made[c][1]:.1f}s vs ~{exp:.1f}s)")
                for (raw, d), chunk in zip(made, chunks):
                    b = align(chunk, d, silences(raw))
                    for i, (key, _) in enumerate(chunk):
                        marks.append({"key": key, "start": round(t + b[i], 2), "end": round(t + b[i + 1], 2)})
                    files += [raw, silence]; t += d + GAP
            except Exception as e:
                print("  !! natural voice unavailable, keeping previous audio:", str(e)[:300])
                return False
            seg = []
        for k, (key, text) in enumerate(seg):
            f = td / f"{k:03d}.mp3"
            await synth(text, f)
            raw = td / f"{k:03d}r.mp3"
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-ar", "24000", "-ac", "1", "-c:a", "libmp3lame", "-b:a", "48k", str(raw)], check=True)
            d = duration(raw)
            marks.append({"key": key, "start": round(t, 2), "end": round(t + d, 2)})
            files += [raw, silence]
            t += d + GAP
        lst = td / "list.txt"
        lst.write_text("".join(f"file '{p}'\n" for p in files))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c:a", "libmp3lame", "-b:a", "48k", "-ar", "24000", "-ac", "1", str(out_base.with_suffix(".mp3"))], check=True)
    meta_path.write_text(json.dumps({"hash": digest, "voice": VOICE, "provider": PROVIDER, "duration": round(t - GAP, 2), "segments": marks}, ensure_ascii=False), "utf-8")
    return True

async def main():
    (ROOT / "audio").mkdir(exist_ok=True)
    only = sys.argv[1:]
    changed = False
    # 免費額度有限：先做今天這則，再做預排的未來故事，最後才補舊的
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
    allp = sorted((ROOT / "stories").glob("????-??-??.json"))
    past = [p for p in allp if p.stem <= today][::-1]
    order = past[:1] + [p for p in allp if p.stem > today] + past[1:]
    for p in order:
        if only and p.stem not in only:
            continue
        changed |= await build(p, "story")
        changed |= await build(p, "talk")
    print("changed" if changed else "nothing to do")

asyncio.run(main())
