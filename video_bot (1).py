"""
YouTube video bot: 10 фото + ниша + сценарий -> видео с английской озвучкой и субтитрами.
pip install aiogram edge-tts
Нужен ffmpeg (и ffprobe) в PATH.
Переменные окружения: BOT_TOKEN, GEMINI_API_KEY, CHANNEL (@твой_канал), ALLOWED_ID (твой Telegram ID)
"""
import asyncio, logging, os, random, re, shutil, tempfile
from pathlib import Path

import aiohttp
import edge_tts
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message, FSInputFile, ReplyKeyboardMarkup, KeyboardButton

BOT_TOKEN = "9108640887:AAGIDI2JXvIRlmVtdn3sVfy2VYM--te1ak8"
GEMINI_KEY = "AQ.Ab8RN6J_MzJ5rZ_tabduzP9Gj08eAwkJDax5mERLqW1-SdTnMQ"
GEMINI_MODEL = "​gemini-4-hydrogen"
CHANNEL = "@ytbchn"
ALLOWED_ID = "6096550279"
VOICE = "en-US-ChristopherNeural"   # один и тот же голос во всех видео
SHOT = 4                            # секунд на кадр
W, H, FPS = 1280, 720, 25
BUTTON = "🎬 Создать видео"

KNOWLEDGE = """You are a senior YouTube scriptwriter for a US/UK audience in business, online income and psychology.
Rules:
- First 15 seconds: a sharp hook (a surprising truth, a costly mistake or an open question). No greetings.
- Promise a clear payoff, then deliver it. Open a new curiosity loop before closing the previous one.
- Short spoken sentences, simple English, "you" focus, a pattern break every 30-60 seconds.
- Use real psychology: loss aversion, compounding habits, social comparison, delayed gratification, fear of starting.
- Business basics: a specific customer, a painful problem, a simple offer, testing demand before spending, profit over revenue.
- Give real actionable value with concrete examples.
- Never promise guaranteed or fast income, never invent statistics, testimonials or personal results. Mention that results vary.
- One soft call to action in the middle and one at the end."""

dp = Dispatcher()
sessions = {}
render_lock = asyncio.Semaphore(1)
keyboard = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BUTTON)]], resize_keyboard=True)

HELP = """Инструкция:
1) Возьмите 10 изображений, подходящих для видео
2) Напишите нишу для видео
3) Напишите сценарий
4) Отправьте всё в 1 сообщении

Подпись к альбому из 10 фото:
бизнес
8
текст сценария

(1 строка: ниша, 2 строка: минуты от 1 до 14)
Подпись в Telegram короткая, поэтому длинный сценарий отправьте следом текстом или файлом .txt."""


async def run(*args, cwd=None):
    p = await asyncio.create_subprocess_exec(*map(str, args), cwd=cwd,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, err = await p.communicate()
    if p.returncode:
        raise RuntimeError(err.decode(errors="ignore")[-600:])
    return out.decode()


async def write_script(niche, script, minutes):
    if not GEMINI_KEY:
        if re.search("[а-яА-Я]", script):
            raise RuntimeError("Без GEMINI_API_KEY сценарий должен быть на английском.")
        return script
    prompt = (f"Niche: {niche}\nRewrite and expand the draft below into an English voiceover of about "
              f"{minutes * 150} words. The call to action invites viewers to the Telegram channel {CHANNEL} "
              f"(link in the description) where a paid course is available.\n"
              f"Return ONLY the spoken text, no headings, notes or markdown.\n\nDraft:\n{script}")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
    body = {"systemInstruction": {"parts": [{"text": KNOWLEDGE}]},
            "contents": [{"parts": [{"text": prompt}]}]}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as s:
        async with s.post(url, json=body, headers={"x-goog-api-key": GEMINI_KEY}) as r:
            data = await r.json()
    if "candidates" not in data:
        raise RuntimeError(f"Gemini: {data.get('error', {}).get('message', data)}")
    return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"]).strip()


def stamp(t):
    ms = int(t * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


async def voiceover(text, work):
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", " ".join(text.split())) if re.search(r"\w", s)]
    limit = asyncio.Semaphore(4)

    async def speak(i, sentence):
        async with limit:
            mp3 = work / f"v{i}.mp3"
            for attempt in range(3):
                try:
                    await edge_tts.Communicate(sentence, VOICE, rate="+5%").save(str(mp3))
                    break
                except Exception:
                    if attempt == 2:
                        raise
                    await asyncio.sleep(2)
            wav = work / f"v{i}.wav"
            await run("ffmpeg", "-y", "-i", mp3, "-ar", 24000, "-ac", 1, wav)
            d = await run("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", wav)
            return float(d)

    durations = await asyncio.gather(*(speak(i, s) for i, s in enumerate(sentences)))
    t, n, subs = 0.0, 1, []
    for sentence, d in zip(sentences, durations):
        words = sentence.split()
        pos = t
        for k in range(0, len(words), 7):
            part = words[k:k + 7]
            end = pos + d * len(part) / len(words)
            subs.append(f"{n}\n{stamp(pos)} --> {stamp(end)}\n{' '.join(part)}\n")
            pos, n = end, n + 1
        t += d
    (work / "subs.srt").write_text("\n".join(subs), encoding="utf-8")
    (work / "audio.txt").write_text("".join(f"file 'v{i}.wav'\n" for i in range(len(sentences))))
    await run("ffmpeg", "-y", "-f", "concat", "-i", "audio.txt", "-c", "copy", "voice.wav", cwd=work)
    return t


async def make_shots(photos, work):
    """10 фото x 4 движения = 40 разных кадров. Рендерим один раз и чередуем: это очень быстро."""
    n = SHOT * FPS
    center = "x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2'"
    moves = [
        f"z='1+0.18*on/{n}':{center}",
        f"z='1.18-0.18*on/{n}':{center}",
        f"z=1.2:x='(iw-iw/zoom)*on/{n}':y='ih/2-ih/zoom/2'",
        f"z=1.2:x='(iw-iw/zoom)*(1-on/{n})':y='ih/2-ih/zoom/2'",
    ]
    limit = asyncio.Semaphore(max(1, (os.cpu_count() or 2) // 2))

    async def shot(m, i, photo):
        async with limit:
            name = f"s{m}_{i}.mp4"
            vf = (f"scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080,"
                  f"zoompan={moves[m]}:d={n}:s={W}x{H}:fps={FPS},format=yuv420p")
            await run("ffmpeg", "-y", "-i", photo, "-vf", vf, "-frames:v", n,
                      "-c:v", "libx264", "-preset", "veryfast", "-crf", 20, work / name)
            return name

    return await asyncio.gather(*(shot(m, i, p) for m in range(4) for i, p in enumerate(photos)))


async def build_video(photos, text, work):
    duration = await voiceover(text, work)
    shots = list(await make_shots(photos, work))
    order = []
    while len(order) * SHOT < duration:
        random.shuffle(shots)
        order += shots
    order = order[:int(duration // SHOT) + 1]
    (work / "video.txt").write_text("".join(f"file '{s}'\n" for s in order))
    # Telegram принимает от бота файлы до 50 МБ, поэтому битрейт считаем по длине
    kbps = min(2000, int(46 * 8192 / duration) - 64)
    style = "FontSize=22,Bold=1,Outline=2,MarginV=35"
    await run("ffmpeg", "-y", "-f", "concat", "-i", "video.txt", "-i", "voice.wav",
              "-vf", f"subtitles=subs.srt:force_style='{style}'",
              "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{kbps}k",
              "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k",
              "-c:a", "aac", "-b:a", "64k", "-t", f"{duration:.2f}",
              "-movflags", "+faststart", "result.mp4", cwd=work)
    return work / "result.mp4", duration


def allowed(m):
    return not ALLOWED_ID or m.from_user.id == ALLOWED_ID


def new_session():
    return {"photos": [], "niche": "", "minutes": 0, "script": [], "timer": None}


def read_text(s, text):
    if not s["niche"]:
        lines = text.strip().split("\n", 2)
        number = re.search(r"\d+", lines[1]) if len(lines) > 1 else None
        if number:
            s["niche"] = lines[0]
            s["minutes"] = max(1, min(14, int(number.group())))
            text = lines[2] if len(lines) > 2 else ""
    if text.strip():
        s["script"].append((text.strip()))


async def start_when_ready(m, bot, uid):
    await asyncio.sleep(5)  # ждём весь альбом и все части сценария
    s = sessions.get(uid)
    if not s:
        return
    missing = []
    if len(s["photos"]) < 10: missing.append(f"фото ({len(s['photos'])}/10)")
    if not s["niche"]: missing.append("ниша и минуты (две строки)")
    if not s["script"]: missing.append("сценарий")
    if missing:
        await m.answer("Жду ещё: " + ", ".join(missing))
        return
    del sessions[uid]
    status = await m.answer("Принял. Делаю видео, это займёт несколько минут ⏳")
    async with render_lock:
        work = Path(tempfile.mkdtemp())
        try:
            photos = []
            for i, file_id in enumerate(s["photos"][:10]):
                photos.append(work / f"p{i}.jpg")
                await bot.download(file_id, destination=photos[-1])
            await status.edit_text("✍️ Пишу сценарий...")
            text = await write_script(s["niche"], "\n".join(s["script"]), s["minutes"])
            await status.edit_text("🎙 Озвучиваю и монтирую...")
            video, duration = await build_video(photos, text, work)
            (work / "script.txt").write_text(text, encoding="utf-8")
            await m.answer_video(FSInputFile(video), width=W, height=H, duration=int(duration),
                                 caption=f"Готово ✅ {int(duration // 60)}:{int(duration % 60):02}",
                                 request_timeout=900)
            await m.answer_document(FSInputFile(work / "script.txt"), caption="Текст озвучки, проверь перед загрузкой")
        except Exception as e:
            logging.exception("render failed")
            await m.answer(f"Ошибка: {str(e)[-600:]}")
        finally:
            shutil.rmtree(work, ignore_errors=True)


@dp.message(CommandStart())
async def start(m: Message):
    if allowed(m):
        await m.answer("Жми кнопку 👇", reply_markup=keyboard)


@dp.message(F.text == BUTTON)
async def create(m: Message):
    if not allowed(m):
        return
    old = sessions.get(m.from_user.id)
    if old and old["timer"]:
        old["timer"].cancel()
    sessions[m.from_user.id] = new_session()
    await m.answer(HELP, reply_markup=keyboard)


@dp.message(F.photo | F.text | F.document)
async def collect(m: Message, bot: Bot):
    uid = m.from_user.id
    s = sessions.get(uid)
    if not allowed(m) or s is None:
        return
    if s["timer"]:
        s["timer"].cancel()
    if m.photo:
        s["photos"].append(m.photo[-1].file_id)
        if m.caption:
            read_text(s, m.caption)
    elif m.document:
        if (m.document.file_name or "").lower().endswith(".txt"):
            data = await bot.download(m.document)
            read_text(s, data.read().decode("utf-8-sig", errors="ignore"))
        else:
            await m.answer("Фото отправляй как фото, сценарий как .txt")
    else:
        read_text(s, m.text)
    if s["timer"]:
        s["timer"].cancel()
    s["timer"] = asyncio.create_task(start_when_ready(m, bot, uid))


async def main():
    logging.basicConfig(level=logging.INFO)
    await dp.start_polling(Bot(BOT_TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
