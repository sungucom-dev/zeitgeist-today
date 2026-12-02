"""
curate.py
Günün analizini okur, Gemini'den 6 SANAT ESERİ ADAYI + 1 müzik ister.
Adayları sırayla Wikipedia'da doğrular; ilk doğrulanan kazanır.
Hiçbir aday doğrulanamazsa kod içindeki kanonik eser havuzundan
(arşivde olmayan) bir eser seçip doğrular — görselsiz gün kalmaz.
Son 60 günün arşivi eser VE müzik tekrarını engeller.
Küratör metni bu dosyada üretilmez — run_daily.py'de Spotify sonrası üretilir.
Sonucu curation.json olarak kaydeder.
"""

import os
import re
import json
import time
import random
import requests
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

INPUT_FILE = "day_analysis.json"
OUTPUT_FILE = "curation.json"
ARCHIVE_DIR = Path("archive")
MODEL_NAME = "gemini-3.1-flash-lite"
USER_AGENT = "ZeitgeistToday/1.0 (https://sungu.com; personal project)"
HISTORY_DAYS = 60

MAX_ROUNDS = 2              # Gemini'den kaç tur aday istenir
CANDIDATES_PER_ROUND = 6    # her turda kaç aday

MAX_RETRIES = 6
RETRY_DELAYS = [30, 60, 120, 240, 480, 600]

HEADERS = {"User-Agent": USER_AGENT}

BAD_PAGE_WORDS = ["museum", "müzesi", "list of", "gallery", "foundation", "airport", "school", "institute"]

# Yedek havuz: hepsi İngilizce Wikipedia'da kendi sayfası ve görseli olan
# kanonik eserler. Gemini adayları tükenirse buradan (arşivde olmayan)
# rastgele biri seçilir ve yine doğrulanır.
FALLBACK_ARTWORKS = [
    ("The Starry Night", "Vincent van Gogh", "1889", "resim"),
    ("Café Terrace at Night", "Vincent van Gogh", "1888", "resim"),
    ("The Potato Eaters", "Vincent van Gogh", "1885", "resim"),
    ("Wheatfield with Crows", "Vincent van Gogh", "1890", "resim"),
    ("The Scream", "Edvard Munch", "1893", "resim"),
    ("The Kiss", "Gustav Klimt", "1908", "resim"),
    ("Girl with a Pearl Earring", "Johannes Vermeer", "1665", "resim"),
    ("The Milkmaid", "Johannes Vermeer", "1658", "resim"),
    ("Las Meninas", "Diego Velázquez", "1656", "resim"),
    ("The Garden of Earthly Delights", "Hieronymus Bosch", "1490–1510", "resim"),
    ("The Tower of Babel", "Pieter Bruegel the Elder", "1563", "resim"),
    ("Hunters in the Snow", "Pieter Bruegel the Elder", "1565", "resim"),
    ("The Night Watch", "Rembrandt", "1642", "resim"),
    ("The Birth of Venus", "Sandro Botticelli", "1485", "resim"),
    ("Primavera", "Sandro Botticelli", "1480", "resim"),
    ("The Creation of Adam", "Michelangelo", "1512", "fresk"),
    ("The School of Athens", "Raphael", "1511", "fresk"),
    ("Liberty Leading the People", "Eugène Delacroix", "1830", "resim"),
    ("The Third of May 1808", "Francisco Goya", "1814", "resim"),
    ("Saturn Devouring His Son", "Francisco Goya", "1823", "resim"),
    ("Wanderer above the Sea of Fog", "Caspar David Friedrich", "1818", "resim"),
    ("The Fighting Temeraire", "J. M. W. Turner", "1839", "resim"),
    ("Impression, Sunrise", "Claude Monet", "1872", "resim"),
    ("Bal du moulin de la Galette", "Pierre-Auguste Renoir", "1876", "resim"),
    ("Luncheon of the Boating Party", "Pierre-Auguste Renoir", "1881", "resim"),
    ("A Sunday Afternoon on the Island of La Grande Jatte", "Georges Seurat", "1886", "resim"),
    ("The Card Players", "Paul Cézanne", "1895", "resim"),
    ("Where Do We Come From? What Are We? Where Are We Going?", "Paul Gauguin", "1898", "resim"),
    ("Les Demoiselles d'Avignon", "Pablo Picasso", "1907", "resim"),
    ("The Old Guitarist", "Pablo Picasso", "1904", "resim"),
    ("The Son of Man", "René Magritte", "1964", "resim"),
    ("The Treachery of Images", "René Magritte", "1929", "resim"),
    ("Nighthawks", "Edward Hopper", "1942", "resim"),
    ("American Gothic", "Grant Wood", "1930", "resim"),
    ("Christina's World", "Andrew Wyeth", "1948", "resim"),
    ("Composition VII", "Wassily Kandinsky", "1913", "resim"),
    ("Broadway Boogie Woogie", "Piet Mondrian", "1943", "resim"),
    ("No. 5, 1948", "Jackson Pollock", "1948", "resim"),
    ("Campbell's Soup Cans", "Andy Warhol", "1962", "resim"),
    ("Marilyn Diptych", "Andy Warhol", "1962", "resim"),
    ("Whaam!", "Roy Lichtenstein", "1963", "resim"),
    ("A Bar at the Folies-Bergère", "Édouard Manet", "1882", "resim"),
    ("Olympia", "Édouard Manet", "1863", "resim"),
    ("The Gleaners", "Jean-François Millet", "1857", "resim"),
    ("Ophelia", "John Everett Millais", "1852", "resim"),
    ("The Lady of Shalott", "John William Waterhouse", "1888", "resim"),
    ("Arnolfini Portrait", "Jan van Eyck", "1434", "resim"),
    ("The Ambassadors", "Hans Holbein the Younger", "1533", "resim"),
    ("The Thinker", "Auguste Rodin", "1904", "heykel"),
    ("David", "Michelangelo", "1504", "heykel"),
    ("The Swing", "Jean-Honoré Fragonard", "1767", "resim"),
    ("Whistler's Mother", "James McNeill Whistler", "1871", "resim"),
    ("The Hay Wain", "John Constable", "1821", "resim"),
    ("Napoleon Crossing the Alps", "Jacques-Louis David", "1801", "resim"),
    ("The Death of Marat", "Jacques-Louis David", "1793", "resim"),
]


# ====================== Arşiv ======================

def load_recent_history():
    if not ARCHIVE_DIR.exists():
        return [], []
    files = sorted(ARCHIVE_DIR.glob("*.json"), reverse=True)[:HISTORY_DAYS]
    artworks, musics = [], []
    for f in files:
        try:
            with open(f, encoding="utf-8") as file:
                data = json.load(file)
            artwork = data.get("artwork")
            if artwork and artwork.get("title"):
                artworks.append({"date": data.get("date"), "title": artwork.get("title"), "artist": artwork.get("artist")})
            music = data.get("music")
            if music and music.get("title"):
                musics.append({"date": data.get("date"), "title": music.get("title"), "artists": music.get("artists")})
        except Exception:
            continue
    return artworks, musics


def format_history_block(artworks, musics):
    if not artworks and not musics:
        return ""
    block = "\n\n=== SON GÜNLERDE SEÇİLEN ESERLER VE MÜZİKLER ===\n"
    block += "Aşağıdaki seçimler zaten yapıldı, BUNLARDAN HİÇBİRİNİ TEKRAR ÖNERME:\n\n"
    if artworks:
        block += "Eserler:\n"
        for a in artworks:
            block += f"  - \"{a['title']}\" / {a['artist']}\n"
    if musics:
        block += "\nMüzikler:\n"
        for m in musics:
            block += f"  - \"{m['title']}\" / {m['artists']}\n"
    block += "\nBu listede olan hiçbir esere veya parçaya geri dönme.\n"
    return block


# ====================== Wikipedia ======================

def wiki_search(query, lang="en", limit=5):
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {"action": "query", "format": "json", "list": "search", "srsearch": query, "srlimit": limit}
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=15)
        r.raise_for_status()
        return r.json().get("query", {}).get("search", [])
    except Exception as e:
        print(f"    ⚠️  Arama hatası: {e}")
        return []


def wiki_page_summary(title, lang="en"):
    url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title)}"
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        data = r.json()
        return {
            "title": data.get("title"),
            "extract": data.get("extract"),
            "page_url": data.get("content_urls", {}).get("desktop", {}).get("page"),
            "thumbnail": data.get("thumbnail", {}).get("source"),
            "originalimage": data.get("originalimage", {}).get("source"),
            "description": data.get("description"),
            "lang": lang,
        }
    except Exception:
        return None


def wiki_page_categories(title, lang="en"):
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {"action": "query", "format": "json", "titles": title, "prop": "categories", "cllimit": 50}
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=15)
        r.raise_for_status()
        pages = r.json().get("query", {}).get("pages", {})
        for page in pages.values():
            return [c.get("title", "") for c in page.get("categories", [])]
    except Exception:
        pass
    return []


def is_specific_artwork_page(title, categories, artist):
    if title.lower().strip() == artist.lower().strip():
        return False
    cats_lower = " ".join(categories).lower()
    artwork_indicators = ["paintings by", "sculptures by", "works by", "artworks", "individual paintings",
                          "individual sculptures", "20th-century paintings", "21st-century paintings",
                          "19th-century paintings", "18th-century paintings", "17th-century paintings",
                          "16th-century paintings", "15th-century paintings", "performance art works",
                          "installations", "lithographs", "engravings", "drawings by", "frescos",
                          "marble sculptures", "bronze sculptures"]
    has_artwork_cat = any(ind in cats_lower for ind in artwork_indicators)
    person_indicators = ["births", "deaths", "living people", "alumni", "people from", "graduates of"]
    has_person_cat = any(ind in cats_lower for ind in person_indicators)
    return has_artwork_cat and not has_person_cat


def _clean(text):
    """Küçük harfe indir, noktalama işaretlerini boşluğa çevir."""
    return re.sub(r"[^\w\s]", " ", (text or "").lower())


def _significant_words(text, min_len=4):
    return [w for w in _clean(text).split() if len(w) >= min_len]


def find_artwork_page_strict(title, artist):
    queries = [f'"{title}"', f'"{title}" {artist}', f'{title} painting', f'{title} artwork']
    seen_titles = set()
    proposed_sig = _significant_words(title)
    artist_last = artist.lower().split()[-1] if artist else ""

    for query in queries:
        results = wiki_search(query, lang="en", limit=5)
        for r in results:
            r_title = r.get("title", "")
            if r_title in seen_titles:
                continue
            seen_titles.add(r_title)
            r_lower = r_title.lower()
            if any(bad in r_lower for bad in ["list of", "video game", "discography", "filmography", "bibliography"]):
                continue
            if r_title.lower().strip() == artist.lower().strip():
                continue

            # SIKI BAŞLIK KONTROLÜ: önerilen başlığın TÜM anlamlı kelimeleri
            # bulunan sayfa başlığında geçmeli.
            found_clean = _clean(r_title)
            if proposed_sig:
                missing = [w for w in proposed_sig if w not in found_clean]
                if missing:
                    print(f"   ⚠️  Başlık uyuşmuyor: '{r_title}' ≠ '{title}', atlanıyor")
                    continue

            cats = wiki_page_categories(r_title, lang="en")
            if not is_specific_artwork_page(r_title, cats, artist):
                continue

            summary = wiki_page_summary(r_title, lang="en")
            if not (summary and summary.get("extract") and summary.get("originalimage")):
                continue

            # SANATÇI KONTROLÜ: sayfa özeti sanatçının soyadını içermeli
            if artist_last and artist_last not in summary["extract"].lower():
                print(f"   ⚠️  Sayfa özeti sanatçıyı ({artist}) içermiyor: '{r_title}', atlanıyor")
                continue

            return summary
    return None


def find_artist_page(artist):
    if not artist:
        return None
    artist_l = _clean(artist).strip()

    # 1) Doğrudan başlık dene — REST summary redirect'leri de çözer
    direct = wiki_page_summary(artist, lang="en")
    if direct and direct.get("extract"):
        t = _clean(direct.get("title")).strip()
        if (t == artist_l or t in artist_l or artist_l in t) and not any(b in t for b in BAD_PAGE_WORDS):
            return direct

    # 2) Arama ile (yedek yol)
    for query in [artist, f"{artist} artist", f"{artist} painter"]:
        for lang in ["en", "tr"]:
            results = wiki_search(query, lang=lang, limit=5)
            for r in results:
                r_title = r.get("title", "")
                m = re.search(r"\((.*?)\)", r_title)
                if m and not any(k in m.group(1).lower() for k in ["artist", "painter", "sculptor", "photograph", "sanatçı", "ressam"]):
                    continue
                base_l = _clean(re.sub(r"\(.*?\)", "", r_title)).strip()
                if not (base_l == artist_l or base_l in artist_l or artist_l in base_l):
                    continue
                if any(b in base_l for b in BAD_PAGE_WORDS):
                    continue
                cats = wiki_page_categories(r_title, lang=lang)
                cats_lower = " ".join(cats).lower()
                if any(k in cats_lower for k in ["artist", "painter", "sculptor", "photographer", "sanatçı", "ressam"]):
                    summary = wiki_page_summary(r_title, lang=lang)
                    if summary and summary.get("extract"):
                        return summary
    return None


# ====================== Gemini ======================

def build_candidates_prompt(analysis, history_block, rejected):
    clusters_summary = ""
    for c in analysis.get("clusters", [])[:15]:
        clusters_summary += f"- [{c.get('importance', '?')}/10] {c.get('title', '')}: {c.get('summary', '')}\n"
    today = datetime.now().strftime("%d %B %Y")

    rejected_block = ""
    if rejected:
        lines = "\n".join(f"  - '{a['title']}' - {a['artist']}" for a in rejected)
        rejected_block = f"\nŞu öneriler az önce REDDEDİLDİ (Wikipedia'da bulunamadı veya tekrar), bunları da önerme:\n{lines}\n"

    return f"""Sen deneyimli bir küratörsün. Görevin: bugünün haberlerinin yarattığı atmosfere uygun {CANDIDATES_PER_ROUND} SANAT ESERİ ADAYI ve BİR müzik parçası seçmek.

BUGÜN: {today}
GÜNÜN RUHU: {analysis.get('day_mood', '')}
BASKIN DUYGU: {analysis.get('dominant_emotion', '')}
ANAHTAR TEMALAR: {', '.join(analysis.get('key_themes', []))}

ÖNE ÇIKAN HABER KÜMELERİ:
{clusters_summary}
{history_block}{rejected_block}
ESER KISITLARI — ÇOK ÖNEMLİ:
1. SADECE gerçekten VAR OLAN ve İngilizce Wikipedia'da KENDİ AYRI SAYFASI olduğundan EMİN olduğun eserleri yaz. Emin değilsen o eseri YAZMA.
2. Eser adı ve sanatçı adı UYDURMA. Sanatçı-eser eşleşmesinden emin ol.
3. Çok ünlü, kanonik müze eserleri tercih et — bilinen bir başyapıt, uydurma bir "keşiften" her zaman iyidir.
4. Film, kitap, müzik albümü YOK — sadece görsel sanat (resim, heykel, fotoğraf, enstalasyon).
5. Yukarıdaki listelerde geçen hiçbir eseri tekrar önerme.
6. {CANDIDATES_PER_ROUND} aday birbirinden FARKLI olsun; günün ruhuna en uygun olan İLK SIRADA.

MÜZİK: Spotify'da bulunabilen gerçek bir parça; sanatçı ve parça adı kesin.

CEVABINI MUTLAKA AŞAĞIDAKİ JSON FORMATINDA VER, başka hiçbir metin ekleme:

{{
  "candidates": [
    {{
      "title": "Eserin tam adı (Wikipedia'daki haliyle, İngilizce)",
      "artist": "Sanatçı tam adı",
      "year": "yapım yılı",
      "medium": "tekniği",
      "form": "resim/heykel/fotoğraf/enstalasyon/video",
      "location": "şu an nerede sergileniyor",
      "description": "Türkçe 2-3 cümlelik tarif, günün ruhuyla bağ kur"
    }}
  ],
  "music": {{
    "title": "Parçanın tam adı",
    "artist": "Sanatçı/grup tam adı",
    "album": "Albüm adı",
    "year": "çıkış yılı",
    "genre": "tür",
    "mood": "atmosfer (3-5 sıfat)",
    "spotify_search": "Spotify aramak için query"
  }}
}}
"""


def build_music_prompt(analysis, exclude_lines):
    return f"""Sen müzik küratörüsün. Günün atmosferine uygun BİR parça öner.

GÜNÜN RUHU: {analysis.get('day_mood', '')}
BASKIN DUYGU: {analysis.get('dominant_emotion', '')}

ŞU PARÇALARI ÖNERME (yakın zamanda kullanıldı):
{exclude_lines}

Spotify'da bulunabilen gerçek bir parça olmalı. CEVABINI MUTLAKA AŞAĞIDAKİ JSON FORMATINDA VER, başka hiçbir metin ekleme:

{{
  "title": "Parçanın tam adı",
  "artist": "Sanatçı/grup tam adı",
  "album": "Albüm adı",
  "year": "çıkış yılı",
  "genre": "tür",
  "mood": "atmosfer (3-5 sıfat)",
  "spotify_search": "Spotify aramak için query"
}}
"""


def call_gemini_with_retry(client, prompt):
    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    temperature=0.9,
                    max_output_tokens=8192,
                ),
            )
            result = json.loads(response.text)
            if isinstance(result, list):
                result = result[0] if result else {}
            return result
        except Exception as e:
            error_str = str(e)
            last_error = e
            is_retryable = any(x in error_str for x in ["503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "timeout", "deadline"])
            if isinstance(e, json.JSONDecodeError):
                raise
            if not is_retryable:
                raise
            if attempt < MAX_RETRIES - 1:
                delay = RETRY_DELAYS[attempt]
                print(f"   ⏳ Gemini hatası (deneme {attempt+1}/{MAX_RETRIES}): {error_str[:100]}")
                print(f"      {delay} saniye bekleniyor...")
                time.sleep(delay)
            else:
                print(f"   ❌ Son denemede de başarısız.")
    raise last_error


def generate_fallback_description(client, analysis, title, artist, year, page):
    """Havuzdan seçilen eser için Türkçe tanıtım üret."""
    prompt = f"""Türkçe 2-3 cümleyle şu sanat eserini tanıt ve günün atmosferiyle kısaca ilişkilendir. Sadece düz metin yaz, tırnak işareti kullanma.

Eser: {title} — {artist} ({year})
Wikipedia özeti: {(page.get('extract') or '')[:400]}
Günün ruhu: {analysis.get('day_mood', '')}"""
    for _ in range(2):
        try:
            r = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.7, max_output_tokens=1024),
            )
            t = (r.text or "").strip()
            if len(t) > 40:
                return t
        except Exception as e:
            print(f"   ⚠️  Tanım üretilemedi: {str(e)[:80]}")
            time.sleep(10)
    return None


def is_in_history(title, artist, history_artworks):
    title_lower = (title or "").lower().strip()
    artist_lower = (artist or "").lower().strip()
    for h in history_artworks:
        h_title = (h.get("title") or "").lower().strip()
        h_artist = (h.get("artist") or "").lower().strip()
        if title_lower == h_title and artist_lower == h_artist:
            return True
        if h_title and title_lower == h_title:
            return True
    return False


def is_music_in_history(title, history_musics):
    t = (title or "").lower().strip()
    if not t:
        return False
    for h in history_musics:
        if t == (h.get("title") or "").lower().strip():
            return True
    return False


def request_new_music(client, analysis, history_musics, banned_titles):
    """Müzik tekrar çıktıysa sadece müziği yenile (2 deneme)."""
    for _ in range(2):
        exclude = [f'- "{m["title"]}" / {m.get("artists", "")}' for m in history_musics]
        exclude += [f'- "{t}"' for t in banned_titles if t]
        prompt = build_music_prompt(analysis, "\n".join(exclude))
        try:
            result = call_gemini_with_retry(client, prompt)
        except Exception as e:
            print(f"   ⚠️  Müzik yenileme hatası: {e}")
            return None
        if isinstance(result, dict) and "music" in result:
            result = result["music"]
        if not isinstance(result, dict):
            continue
        title = result.get("title", "")
        if (title and not is_music_in_history(title, history_musics)
                and all(title.lower().strip() != b.lower().strip() for b in banned_titles)):
            return result
        if title:
            banned_titles.append(title)
    return None


# ====================== Ana Akış ======================

def main():
    if not Path(INPUT_FILE).exists():
        print(f"❌ {INPUT_FILE} bulunamadı.")
        return

    with open(INPUT_FILE, encoding="utf-8") as f:
        data = json.load(f)
    analysis = data["analysis"]

    print(f"🎭 Günün Ruhu: {analysis.get('day_mood', '')[:120]}...")
    print(f"💫 Baskın Duygu: {analysis.get('dominant_emotion', '?')}")

    history_artworks, history_musics = load_recent_history()
    print(f"\n📚 Arşivden {len(history_artworks)} eser, {len(history_musics)} müzik bulundu (son {HISTORY_DAYS} gün)")
    history_block = format_history_block(history_artworks, history_musics)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ GEMINI_API_KEY bulunamadı")
        return

    client = genai.Client(api_key=api_key)

    rejected = []
    selected = None
    artwork_page = None
    music = None
    source = "gemini"

    # --- 1. Gemini aday turları ---
    for round_no in range(1, MAX_ROUNDS + 1):
        print(f"\n{'='*60}")
        print(f"🔄 ADAY TURU {round_no}/{MAX_ROUNDS} ({CANDIDATES_PER_ROUND} aday isteniyor)")
        print(f"{'='*60}")

        prompt = build_candidates_prompt(analysis, history_block, rejected)
        try:
            result = call_gemini_with_retry(client, prompt)
        except Exception as e:
            print(f"❌ Gemini hatası: {e}")
            return

        if isinstance(result.get("music"), dict):
            music = result["music"]

        candidates = result.get("candidates") or []
        # Geriye uyum: eski tek-eser formatı gelirse
        if not candidates and isinstance(result.get("artwork"), dict):
            candidates = [result["artwork"]]

        print(f"   {len(candidates)} aday geldi")

        for cand in candidates[:CANDIDATES_PER_ROUND]:
            if not isinstance(cand, dict):
                continue
            title = cand.get("title", "")
            artist = cand.get("artist", "")
            if not title or not artist:
                continue

            print(f"\n🎨 Aday: '{title}' - {artist} ({cand.get('year', '?')})")

            if is_in_history(title, artist, history_artworks):
                print(f"   ⚠️  Arşivde zaten var, atlanıyor")
                rejected.append({"title": title, "artist": artist})
                continue

            page = find_artwork_page_strict(title, artist)
            if page:
                print(f"   ✓ DOĞRULANDI: {page['page_url']}")
                selected = cand
                artwork_page = page
                break

            print(f"   ✗ Wikipedia'da bulunamadı")
            rejected.append({"title": title, "artist": artist})

        if selected:
            break

    # --- 2. Yedek havuz ---
    if not selected:
        print(f"\n{'='*60}")
        print(f"🛟 Gemini adayları tükendi — kanonik yedek havuzdan seçiliyor")
        print(f"{'='*60}")
        pool = list(FALLBACK_ARTWORKS)
        random.shuffle(pool)
        for (t, a, y, form) in pool:
            if is_in_history(t, a, history_artworks):
                continue
            print(f"\n🎨 Havuz adayı: '{t}' - {a}")
            page = find_artwork_page_strict(t, a)
            if not page:
                print(f"   ✗ Doğrulanamadı, sıradaki")
                continue
            print(f"   ✓ DOĞRULANDI: {page['page_url']}")
            desc = generate_fallback_description(client, analysis, t, a, y, page)
            selected = {
                "title": t, "artist": a, "year": y,
                "medium": "", "form": form, "location": "",
                "description": desc or (page.get("extract") or "")[:300],
            }
            artwork_page = page
            source = "fallback_pool"
            break

    # --- 3. Son çare: doğrulanmamış son aday ---
    if not selected:
        print(f"\n⚠️  Havuzdan da eser çıkmadı (beklenmedik durum)")
        selected = ({"title": rejected[-1]["title"], "artist": rejected[-1]["artist"]}
                    if rejected else {})
        artwork_page = None

    # --- Sanatçı sayfası ---
    artist_name = selected.get("artist", "")
    artist_page = None
    if artist_name:
        print(f"\n🔍 Sanatçı sayfası aranıyor: {artist_name}")
        artist_page = find_artist_page(artist_name)
        if artist_page:
            print(f"   ✓ {artist_page['page_url']}")

    # --- Müzik tekrar kontrolü ---
    music = music or {}
    if music.get("title") and is_music_in_history(music["title"], history_musics):
        print(f"\n⚠️  Müzik son {HISTORY_DAYS} günde kullanılmış: {music.get('title')} — yenisi isteniyor...")
        new_music = request_new_music(client, analysis, history_musics, [music.get("title", "")])
        if new_music and new_music.get("title"):
            print(f"   ✓ Yeni parça: {new_music.get('title')} - {new_music.get('artist')}")
            music = new_music
        else:
            print(f"   ⚠️  Yenisi bulunamadı, mevcut öneriyle devam ediliyor")

    # --- Özet ---
    print(f"\n{'='*60}")
    print(f"🖼️  ESER ({'DOĞRULANDI' if artwork_page else 'DOĞRULANAMADI'})")
    print(f"{'='*60}")
    print(f"  Başlık: {selected.get('title')}")
    print(f"  Sanatçı: {selected.get('artist')}")
    print(f"  Kaynak: {'Gemini önerisi' if source == 'gemini' else 'Yedek havuz'}")
    if artwork_page:
        print(f"  ✓ Wikipedia: {artwork_page['page_url']}")
        print(f"  ✓ Görsel: {artwork_page['originalimage']}")

    print(f"\n{'='*60}")
    print(f"🎵 MÜZİK")
    print(f"{'='*60}")
    print(f"  Parça: {music.get('title')} - {music.get('artist')}")
    print(f"  Albüm: {music.get('album')} ({music.get('year')})")

    output = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_used": MODEL_NAME,
        "attempts": len(rejected) + 1,
        "failed_attempts": rejected,
        "verified": bool(artwork_page),
        "source": source,
        "history_count": len(history_artworks),
        "day_mood": analysis.get("day_mood"),
        "dominant_emotion": analysis.get("dominant_emotion"),
        "curation": {"artwork": selected, "music": music},
        "artwork_page": artwork_page,
        "artist_page": artist_page,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"\n💾 Kaydedildi: {OUTPUT_FILE}")
    print(f"📊 Reddedilen aday: {len(rejected)} | Kaynak: {source}")


if __name__ == "__main__":
    main()
