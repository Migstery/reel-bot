"""Telegram-бот: присылаешь видео-мемы -> получаешь вертикальные ролики по шаблону.
Переменные окружения: BOT_TOKEN (от @BotFather), OWNER_ID (твой Telegram ID; пока не задан, бот только сообщит ID)."""
import os, queue, shutil, tempfile, threading, time, traceback
import requests
import render

TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER = int(os.environ.get("OWNER_ID") or 0)
WORKERS = int(os.environ.get("WORKERS") or 2)
API = f"https://api.telegram.org/bot{TOKEN}"
FILE_API = f"https://api.telegram.org/file/bot{TOKEN}"
S = requests.Session()
q: "queue.Queue[dict]" = queue.Queue()
pending = 0
lock = threading.Lock()
tpl_lock = threading.Lock()


def call(method, _t=60, **params):
    r = S.post(f"{API}/{method}", data=params, timeout=_t)
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(j.get("description", "telegram error"))
    return j["result"]


def say(chat, text, **kw):
    try:
        return call("sendMessage", chat_id=chat, text=text, **kw)
    except Exception:
        traceback.print_exc()


def stage(job, text):
    if job.get("status_id"):
        try:
            call("editMessageText", chat_id=job["chat"], message_id=job["status_id"], text=text)
        except Exception:
            pass


def download(file_id, dest):
    info = call("getFile", file_id=file_id)
    with S.get(f"{FILE_API}/{info['file_path']}", stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            shutil.copyfileobj(r.raw, f, 1 << 20)


def worker():
    global pending
    while True:
        job = q.get()
        tmp = tempfile.mkdtemp(prefix="reel_")
        status_id = job.get("status_id")
        try:
            src = os.path.join(tmp, "in" + job["ext"])
            out = os.path.join(tmp, "out.mp4")
            stage(job, f"⬇️ {job['name']}: скачиваю")
            try:
                download(job["file_id"], src)
            except RuntimeError as e:
                raise RuntimeError("Файл слишком большой для бота (лимит Telegram 20 МБ) или не скачался: " + str(e))
            with tpl_lock:
                tpl = render.load_template()
            stage(job, f"🎞 {job['name']}: рендерю (может занять несколько минут)")
            t0 = time.time()
            info = render.render(tpl, src, out)
            print(f"render {job['name']}: {time.time() - t0:.1f}s", flush=True)
            stage(job, f"📤 {job['name']}: отправляю")
            with open(out, "rb") as f:
                S.post(f"{API}/sendVideo", data={
                    "chat_id": job["chat"], "supports_streaming": "true", "width": render.W, "height": render.H,
                    "duration": int(info["duration"]), "caption": job["name"],
                }, files={"video": (job["name"] + "_reel.mp4", f, "video/mp4")}, timeout=600).raise_for_status()
            if status_id:
                try:
                    call("deleteMessage", chat_id=job["chat"], message_id=status_id)
                except Exception:
                    pass
        except Exception as e:
            traceback.print_exc()
            say(job["chat"], f"❌ {job['name']}: {str(e)[:300]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
            with lock:
                pending -= 1
            q.task_done()


def enqueue(msg, file_id, name, ext):
    global pending
    with lock:
        pending += 1
        n = pending
    st = say(msg["chat"]["id"], f"⏳ {name}: в очереди ({n})")
    q.put({"chat": msg["chat"]["id"], "file_id": file_id, "name": name, "ext": ext,
           "status_id": st["message_id"] if st else None})


def set_asset(msg, kind, file_id, ext):
    with tpl_lock:
        t = render.load_template()
        fname = f"{kind}-{int(time.time())}{ext}"
        os.makedirs(render.TPL_DIR, exist_ok=True)
        download(file_id, os.path.join(render.TPL_DIR, fname))
        t["bgFile" if kind == "bg" else "bannerFile"] = fname
        render.save_template(t)
    say(msg["chat"]["id"], "✅ Фон обновлён" if kind == "bg" else "✅ Баннер обновлён")


def get_path(t, p):
    for k in p.split("."):
        t = t[k]
    return t


def cmd_set(chat, args):
    if len(args) != 2:
        return say(chat, "Формат: /set meme.cx 540")
    path, val = args
    with tpl_lock:
        t = render.load_template()
        try:
            cur = get_path(t, path)
            parts = path.split(".")
            if isinstance(cur, bool):
                new = val.lower() in ("1", "true", "да", "on", "вкл")
            elif isinstance(cur, (int, float)):
                new = float(val) if "." in val else int(val)
            else:
                new = val
            d = t
            for k in parts[:-1]:
                d = d[k]
            d[parts[-1]] = new
        except (KeyError, TypeError, ValueError):
            return say(chat, "Не понял параметр или значение. /template покажет все параметры.")
        render.save_template(t)
    say(chat, f"✅ {path} = {new}")


HELP = (
    "Пришли видео-мем (можно много подряд) — верну готовый ролик 1080×1920 по шаблону.\n\n"
    "Шаблон:\n"
    "• картинка с подписью /bg — задать фон\n"
    "• файл (не сжатое фото) с подписью /banner — задать баннер, /nobanner — убрать\n"
    "• /template — текущие настройки\n"
    "• /set параметр значение, например:\n"
    "  /set meme.shape rect  (circle или rect)\n"
    "  /set meme.w 800   /set meme.cx 540   /set meme.cy 1000\n"
    "  /set border.on 1   /set border.color #ff00aa\n"
    "  /set banner.rotate 45   /set banner.cy 250\n\n"
    "Удобнее настроить шаблон в веб-версии и скопировать папку template в бота."
)


def handle(msg):
    chat = msg["chat"]["id"]
    uid = msg.get("from", {}).get("id")
    if not OWNER:
        return say(chat, f"Твой Telegram ID: {uid}\nПропиши его в переменную OWNER_ID и перезапусти бота.")
    if uid != OWNER:
        return
    text = (msg.get("text") or msg.get("caption") or "").strip()
    cmd, *args = text.split()
    cmd = cmd.split("@")[0].lower() if cmd.startswith("/") else ""

    doc = msg.get("document") or {}
    mime = doc.get("mime_type", "")
    ext_of = lambda n, d: os.path.splitext(n or "")[1].lower() or d

    if cmd == "/bg" or cmd == "/banner":
        kind = "bg" if cmd == "/bg" else "banner"
        if msg.get("photo"):
            return set_asset(msg, kind, msg["photo"][-1]["file_id"], ".jpg")
        if doc and (mime.startswith("image/") or mime.startswith("video/")):
            return set_asset(msg, kind, doc["file_id"], ext_of(doc.get("file_name"), ".png"))
        return say(chat, "Прикрепи картинку (для баннера с прозрачностью — как файл) и напиши подпись " + cmd)
    if cmd == "/nobanner":
        with tpl_lock:
            t = render.load_template(); t["bannerFile"] = None; render.save_template(t)
        return say(chat, "✅ Баннер убран")
    if cmd == "/set":
        return cmd_set(chat, args)
    if cmd == "/template":
        t = render.load_template()
        lines = [f"фон: {'есть' if t['bgFile'] else 'НЕТ (пришли картинку с подписью /bg)'}",
                 f"баннер: {'есть' if t['bannerFile'] else 'нет'}"]
        for sec in ("meme", "banner", "border"):
            lines.append(f"{sec}: " + ", ".join(f"{k}={v}" for k, v in t[sec].items()))
        return say(chat, "\n".join(lines))
    if cmd == "/diag":
        import subprocess
        t = render.load_template()
        def ver(c):
            try:
                return subprocess.run([c, "-version"], capture_output=True, text=True).stdout.splitlines()[0]
            except Exception as e:
                return f"НЕТ ({e})"
        bg = t.get("bgFile")
        ok = bg and os.path.exists(os.path.join(render.TPL_DIR, bg))
        lines = [f"ffmpeg: {ver(render.FFMPEG)}", f"ffprobe: {render.FFPROBE or 'не нужен (встроенный режим)'}",
                 f"фон: {bg} ({'файл есть' if ok else 'ФАЙЛА НЕТ'})", f"CPU: {os.cpu_count()}",
                 f"в очереди/в работе: {pending}"]
        return say(chat, "\n".join(lines))
    if cmd in ("/start", "/help"):
        return say(chat, HELP)

    # видео
    v = msg.get("video") or msg.get("animation") or msg.get("video_note")
    if v:
        name = os.path.splitext(v.get("file_name") or "video")[0]
        return enqueue(msg, v["file_id"], name, ".mp4")
    if doc and mime.startswith("video/"):
        return enqueue(msg, doc["file_id"], os.path.splitext(doc.get("file_name") or "video")[0], ext_of(doc.get("file_name"), ".mp4"))
    if text:
        say(chat, "Пришли видео или /help")


def main():
    if not TOKEN:
        raise SystemExit("Не задана переменная BOT_TOKEN")
    for _ in range(WORKERS):
        threading.Thread(target=worker, daemon=True).start()
    me = call("getMe")
    import shutil as _sh
    print("ffmpeg:", _sh.which("ffmpeg"), "ffprobe:", _sh.which("ffprobe"), flush=True)
    print(f"Бот запущен: @{me['username']}, OWNER_ID={'не задан' if not OWNER else OWNER}")
    offset = 0
    while True:
        try:
            for u in call("getUpdates", _t=70, offset=offset, timeout=30):
                offset = u["update_id"] + 1
                if "message" in u:
                    try:
                        handle(u["message"])
                    except Exception:
                        traceback.print_exc()
        except Exception:
            traceback.print_exc()
            time.sleep(3)


if __name__ == "__main__":
    main()
