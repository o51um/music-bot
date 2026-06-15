import telebot
import os
from dotenv import load_dotenv
load_dotenv()
import yt_dlp
import imageio_ffmpeg
import threading
import json
import subprocess
import requests
import base64
from datetime import datetime
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton

bot = telebot.TeleBot(os.environ.get("BOT_TOKEN"))
AUDD_API_KEY = os.environ.get("AUDD_API_KEY")

FFMPEG_PATH = imageio_ffmpeg.get_ffmpeg_exe()

ADMIN_USERNAME = "@o51um"
DATA_FILE = "users_data.json"
SEARCH_RESULTS = 5

os.makedirs("downloads", exist_ok=True)
os.makedirs("voice", exist_ok=True)

pending_queries = {}
user_locks = {}
user_busy = {}
admin_broadcast_state = {}


def recognize_with_audd(file_path):
    """Распознаёт трек через Audd.io"""
    try:
        with open(file_path, 'rb') as f:
            data = f.read()
        
        response = requests.post(
            'https://api.audd.io/',
            data={'api_token': AUDD_API_KEY, 'return': 'apple_music,spotify'},
            files={'file': data}
        )
        
        result = response.json()
        
        if result.get('status') == 'success' and result.get('result'):
            track = result['result']
            title = track.get('title', 'Неизвестно')
            artist = track.get('artist', 'Неизвестен')
            
            return {
                'title': title,
                'artist': artist,
                'query': f"{artist} {title}"
            }
        
        return None
    except Exception as e:
        print(f"Audd error: {e}")
        return None


def is_admin(user_id, username):
    if username and f"@{username}".lower() == ADMIN_USERNAME.lower():
        return True
    return False


def load_users():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {"users": []}


def save_user(user_id, username, first_name):
    data = load_users()
    for user in data["users"]:
        if user["id"] == user_id:
            user["username"] = username
            user["first_name"] = first_name
            user["last_active"] = datetime.now().isoformat()
            break
    else:
        data["users"].append({
            "id": user_id, "username": username, "first_name": first_name,
            "first_seen": datetime.now().isoformat(), "last_active": datetime.now().isoformat()
        })
    
    with open(DATA_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_user_lock(user_id):
    if user_id not in user_locks:
        user_locks[user_id] = threading.Lock()
    return user_locks[user_id]


def is_url(text):
    return text.startswith('http://') or text.startswith('https://')


def get_platform(url):
    if 'soundcloud.com' in url.lower():
        return 'soundcloud'
    return None


def get_base_ydl_opts():
    return {
        'quiet': True, 'no_warnings': True, 'ffmpeg_location': FFMPEG_PATH,
        'age_limit': 99,
        'headers': {'User-Agent': 'Mozilla/5.0'}
    }


def find_best_quality(url, desired_quality):
    try:
        ydl_opts = {**get_base_ydl_opts(), 'listformats': True}
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            formats = info.get('formats', [])
            audio_formats = []
            for fmt in formats:
                abr = fmt.get('abr')
                if abr: audio_formats.append(int(abr))
            if not audio_formats: return desired_quality
            audio_formats.sort(reverse=True)
            desired = int(desired_quality)
            if desired in audio_formats: return desired_quality
            if desired > max(audio_formats): return str(max(audio_formats))
            return str(min(audio_formats, key=lambda x: abs(x - desired)))
    except:
        return desired_quality


@bot.message_handler(commands=['start'])
def start(message):
    save_user(message.chat.id, message.from_user.username, message.from_user.first_name)
    
    if is_admin(message.chat.id, message.from_user.username):
        bot.send_message(message.chat.id,
            "🎧 Привет, хозяин! 👑\n\n"
            "📢 /say — рассылка\n"
            "👥 /users — статистика\n\n"
            "🎤 Отправь голосовое/видео с песней — распознаю как Shazam!"
        )
    else:
        bot.send_message(message.chat.id,
            "🎧 Привет!\n\n"
            "1️⃣ Напиши название трека\n"
            "2️⃣ 🎤 Отправь голосовое с песней — распознаю!\n"
            "3️⃣ Отправь ссылку SoundCloud"
        )


@bot.message_handler(content_types=['voice', 'video_note'])
def shazam_handler(message):
    user_id = message.chat.id
    save_user(user_id, message.from_user.username, message.from_user.first_name)
    
    if user_busy.get(user_id, False):
        bot.send_message(user_id, "⏳ Подожди...")
        return
    
    status_msg = bot.send_message(user_id, "🎤 Распознаю музыку...")
    
    try:
        if message.content_type == 'voice':
            file_id = message.voice.file_id
        else:
            file_id = message.video_note.file_id
        
        file_info = bot.get_file(file_id)
        downloaded = bot.download_file(file_info.file_path)
        
        input_path = f"voice/{user_id}_input.ogg"
        wav_path = f"voice/{user_id}_audio.wav"
        
        with open(input_path, 'wb') as f:
            f.write(downloaded)
        
        subprocess.run([
            FFMPEG_PATH, '-i', input_path,
            '-ar', '44100', '-ac', '1', '-t', '15',
            '-b:a', '128k', wav_path
        ], check=True, capture_output=True)
        
        result = recognize_with_audd(wav_path)
        
        for p in [input_path, wav_path]:
            if os.path.exists(p): os.remove(p)
        
        if result:
            bot.edit_message_text(
                f"🎵 Распознано: {result['artist']} — {result['title']}\n🔍 Ищу...",
                user_id, status_msg.message_id
            )
            message.text = result['query']
            threading.Thread(target=process_search, args=(message,)).start()
        else:
            bot.edit_message_text("❌ Не распознано. Попробуй громче или другой отрывок.", user_id, status_msg.message_id)
    
    except Exception as e:
        bot.edit_message_text("❌ Ошибка", user_id, status_msg.message_id)
        print(f"Shazam error: {e}")


@bot.message_handler(commands=['say'])
def broadcast(message):
    user_id = message.chat.id
    if not is_admin(user_id, message.from_user.username):
        bot.send_message(user_id, "❌ Недоступно")
        return
    
    text = message.text.replace('/say', '', 1).strip()
    if not text:
        bot.send_message(user_id, "📢 /say Текст | /say Текст | картинка")
        return
    
    if "|" in text:
        parts = text.split("|", 1)
        admin_broadcast_state[user_id] = {"text": parts[0].strip(), "waiting_for": "photo"}
        bot.send_message(user_id, "✅ Отправь картинку")
    else:
        send_broadcast(user_id, text)


@bot.message_handler(content_types=['photo'], func=lambda m: m.chat.id in admin_broadcast_state)
def broadcast_with_photo(message):
    user_id = message.chat.id
    if user_id not in admin_broadcast_state: return
    state = admin_broadcast_state[user_id]
    if state["waiting_for"] == "photo":
        text = state["text"]
        photo_id = message.photo[-1].file_id
        caption = message.caption if message.caption else text
        send_broadcast_with_photo(user_id, photo_id, caption)
        del admin_broadcast_state[user_id]


def send_broadcast(admin_id, text):
    data = load_users()
    users = data["users"]
    success = blocked = 0
    status_msg = bot.send_message(admin_id, f"📤 Рассылка {len(users)}...")
    for user in users:
        try:
            bot.send_message(user["id"], f"📢 {text}")
            success += 1
        except: blocked += 1
    bot.edit_message_text(f"✅ {success} | 🚫 {blocked}", admin_id, status_msg.message_id)


def send_broadcast_with_photo(admin_id, photo_id, caption):
    data = load_users()
    users = data["users"]
    success = blocked = 0
    status_msg = bot.send_message(admin_id, f"📤 Рассылка фото {len(users)}...")
    for user in users:
        try:
            bot.send_photo(user["id"], photo_id, caption=f"📢 {caption}")
            success += 1
        except: blocked += 1
    bot.edit_message_text(f"✅ {success} | 🚫 {blocked}", admin_id, status_msg.message_id)


@bot.message_handler(commands=['users'])
def show_users(message):
    if not is_admin(message.chat.id, message.from_user.username):
        bot.send_message(message.chat.id, "❌ Недоступно")
        return
    data = load_users()
    users = data["users"]
    text = f"👥 Всего: {len(users)}\nПоследние 5:\n"
    for user in users[-5:]:
        name = f"@{user['username']}" if user.get("username") else user["first_name"]
        text += f"• {name}\n"
    bot.send_message(message.chat.id, text)


@bot.message_handler(func=lambda m: True)
def handle_message(message):
    user_id = message.chat.id
    save_user(user_id, message.from_user.username, message.from_user.first_name)
    
    if user_busy.get(user_id, False):
        bot.send_message(user_id, "⏳ Подожди...")
        return
    
    text = message.text.strip()
    
    if is_url(text):
        platform = get_platform(text)
        if platform == 'soundcloud':
            threading.Thread(target=process_soundcloud, args=(message, text)).start()
        else:
            bot.send_message(user_id, "❌ Только SoundCloud")
    else:
        threading.Thread(target=process_search, args=(message,)).start()


def process_search(message):
    user_id = message.chat.id
    lock = get_user_lock(user_id)
    
    with lock:
        user_busy[user_id] = True
        try:
            query = message.text.strip()
            if len(query) < 2: return bot.send_message(user_id, "❌ Короткий запрос")
            
            search_query = f"ytsearch{SEARCH_RESULTS}:{query}"
            status_msg = bot.send_message(user_id, f"🔍 Ищу: {query}...")
            
            try:
                with yt_dlp.YoutubeDL({**get_base_ydl_opts(), 'extract_flat': True}) as ydl:
                    info = ydl.extract_info(search_query, download=False)
                    if 'entries' in info and info['entries']:
                        tracks = info['entries']
                        pending_queries[user_id] = {'tracks': [], 'source': 'youtube'}
                        text = f"🎵 Найдено {len(tracks)}:\n\n"
                        markup = InlineKeyboardMarkup(row_width=1)
                        for i, t in enumerate(tracks, 1):
                            dur = t.get('duration')
                            ds = f"{int(dur)//60}:{int(dur)%60:02d}" if dur else "??:??"
                            title = str(t.get('title', '???'))
                            up = str(t.get('uploader', '???'))
                            url = t.get('url') or t.get('webpage_url')
                            pending_queries[user_id]['tracks'].append({'url': url, 'title': title, 'uploader': up})
                            text += f"{i}. {up} — {title} ⏱ {ds}\n\n"
                            markup.add(InlineKeyboardButton(f"{i}. {up} — {title}", callback_data=f"select_{i-1}"))
                        markup.add(InlineKeyboardButton("❌ Отмена", callback_data="cancel"))
                        try: bot.delete_message(user_id, status_msg.message_id)
                        except: pass
                        bot.send_message(user_id, text + "Выбери:", reply_markup=markup)
                    else:
                        bot.edit_message_text("❌ Ничего", user_id, status_msg.message_id)
            except Exception as e:
                bot.edit_message_text("❌ Ошибка", user_id, status_msg.message_id)
                print(f"Search: {e}")
        finally:
            user_busy[user_id] = False


@bot.callback_query_handler(func=lambda call: call.data.startswith("select_"))
def select_track(call):
    user_id = call.message.chat.id
    i = int(call.data.replace("select_", ""))
    if user_id not in pending_queries or 'tracks' not in pending_queries[user_id]: return bot.answer_callback_query(call.id, "❌")
    tracks = pending_queries[user_id]['tracks']
    if i >= len(tracks): return bot.answer_callback_query(call.id, "❌")
    s = tracks[i]
    pending_queries[user_id] = {'url': s['url'], 'title': s['title'], 'uploader': s['uploader'], 'source': 'youtube'}
    markup = InlineKeyboardMarkup(row_width=2)
    for q in ["128","192","256","320"]:
        markup.add(InlineKeyboardButton(f"⚡ {q}" if q=="128" else f"🎵 {q}" if q=="192" else f"🎧 {q}" if q=="256" else f"🔥 {q}", callback_data=f"quality_{q}"))
    markup.add(InlineKeyboardButton("❌ Отмена", callback_data="cancel"))
    bot.edit_message_text(f"🎵 {s['uploader']} — {s['title']}\n\nКачество:", call.message.chat.id, call.message.message_id, reply_markup=markup)


def process_soundcloud(message, url):
    user_id = message.chat.id
    with get_user_lock(user_id):
        user_busy[user_id] = True
        try:
            st = bot.send_message(user_id, "🔍 Инфо...")
            try:
                with yt_dlp.YoutubeDL(get_base_ydl_opts()) as ydl:
                    info = ydl.extract_info(url, download=False)
                    title = str(info.get('title', '???'))
                    up = str(info.get('uploader', '???'))
                    dur = info.get('duration', 0)
                    ds = f"{int(dur)//60}:{int(dur)%60:02d}" if dur else "??:??"
                    pending_queries[user_id] = {'url': url, 'title': title, 'uploader': up, 'source': 'soundcloud'}
                    bot.delete_message(user_id, st.message_id)
                    markup = InlineKeyboardMarkup(row_width=2)
                    for q in ["128","192","256","320"]:
                        markup.add(InlineKeyboardButton(q, callback_data=f"quality_{q}"))
                    markup.add(InlineKeyboardButton("❌ Отмена", callback_data="cancel"))
                    bot.send_message(user_id, f"🎧 {up} — {title} ⏱ {ds}\n\nКачество:", reply_markup=markup)
            except: bot.edit_message_text("❌", user_id, st.message_id)
        finally:
            user_busy[user_id] = False


@bot.callback_query_handler(func=lambda call: call.data.startswith("quality_"))
def download_track(call):
    user_id = call.message.chat.id
    if user_busy.get(user_id, False): return bot.answer_callback_query(call.id, "⏳")
    threading.Thread(target=process_download, args=(call,)).start()


def process_download(call):
    user_id = call.message.chat.id
    q = call.data.replace("quality_", "")
    with get_user_lock(user_id):
        user_busy[user_id] = True
        try:
            if user_id not in pending_queries or 'url' not in pending_queries[user_id]: return bot.answer_callback_query(call.id, "❌")
            d = pending_queries[user_id]
            url, title, up, src = d['url'], d['title'], d['uploader'], d['source']
            sn = "SC" if src == 'soundcloud' else "YT"
            
            bot.edit_message_text("🔍 Качество...", user_id, call.message.message_id)
            aq = find_best_quality(url, q)
            n = f" ({aq} вместо {q})" if aq != q else ""
            
            bot.edit_message_text(f"⏳ {up} — {title} ({aq} kbps){n}", user_id, call.message.message_id)
            
            ydl_opts = {**get_base_ydl_opts(), 'format': 'bestaudio/best',
                       'postprocessors': [{'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': aq}],
                       'outtmpl': f'downloads/{user_id}_t.%(ext)s'}
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl: ydl.download([url])
            fp = f"downloads/{user_id}_t.mp3"
            
            if os.path.getsize(fp) > 50*1024*1024 and int(aq) > 128:
                bot.edit_message_text("⚠️ 128...", user_id, call.message.message_id)
                ydl_opts['postprocessors'][0]['preferredquality'] = "128"; aq = "128"
                with yt_dlp.YoutubeDL(ydl_opts) as ydl2: ydl2.download([url])
            
            with open(fp, 'rb') as f:
                bot.send_audio(user_id, f, title=title, performer=up,
                             caption=f"🎧 {up} — {title}\n📡 {sn} | 📻 {aq} kbps{n}")
            bot.delete_message(user_id, call.message.message_id)
            if os.path.exists(fp): os.remove(fp)
            if user_id in pending_queries: del pending_queries[user_id]
        except Exception as e:
            bot.edit_message_text("❌", user_id, call.message.message_id)
            print(f"DL err: {e}")
        finally:
            user_busy[user_id] = False


@bot.callback_query_handler(func=lambda call: call.data == "cancel")
def cancel_download(call):
    user_id = call.message.chat.id
    if user_id in pending_queries: del pending_queries[user_id]
    bot.edit_message_text("❌ Отменено", user_id, call.message.message_id)


print("🎧 Бот + Shazam (Audd.io) запущен!")
bot.polling(none_stop=True)