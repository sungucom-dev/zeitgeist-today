"""
fix_day_artwork.py
Geçmiş bir günün arşiv dosyasındaki (archive/YYYY-MM-DD.json) doğrulanmamış
veya görselsiz eseri, o günün ruhuna uygun DOĞRULANMIŞ bir eserle değiştirir
ve küratör metnini yeni esere göre yeniden yazar.
Günün haberlerine, müziğine, havasına ve today.json'a DOKUNMAZ.

curate.py ile aynı klasörde durmalı (fonksiyonlarını oradan alır).

Kullanım:
  python fix_day_artwork.py --date 2026-09-20
  python fix_day_artwork.py --date 2026-09-20 --skip-push
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from dotenv import load_dotenv
from google import genai
from google.genai import types

from curate import (
    MODEL_NAME, CANDIDATES_PER_ROUND, FALLBACK_ARTWORKS,
    load_recent_history, format_history_block, is_in_history,
    find_artwork_page_strict, find_artist_page,
    build_candidates_prompt, call_gemini_with_retry, generate_fallback_description,
)

load_dotenv()
ARCHIVE_DIR = Path("archive")


def make_analysis(day):
    """Arşiv dosyasındaki mood/clusters'ı curate fonksiyonlarının beklediği biçime çevir."""
    mood = day.get("mood") or {}
    return {
        "day_mood": mood.get("description", ""),
        "dominant_emotion": mood.get("dominant_emotion", ""),
        "key_themes": mood.get("key_themes", []) or [],
        "clusters": day.get("clusters", []) or [],
    }


def regen_curator(client, analysis, artwork, music):
    """Küratör metnini yeni esere ve günün GERÇEK müziğine göre yeniden yaz."""
    prompt = f"""Sen deneyimli bir sanat ve müzik küratörüsün. Aşağıdaki bilgilere dayanarak Türkçe, edebi ve düşünceli bir küratör yorumu yaz.

GÜNÜN RUHU: {analysis.get('day_mood', '')}
BASKIN DUYGU: {analysis.get('dominant_emotion', '')}
ANAHTAR TEMALAR: {', '.join(analysis.get('key_themes', []))}

SEÇİLEN SANAT ESERİ:
- Eser: {artwork.get('title', '')} ({artwork.get('year', '')})
- Sanatçı: {artwork.get('artist', '')}
- Açıklama: {(artwork.get('wikipedia_extract') or artwork.get('description') or '')[:300]}

ÇALACAK MÜZİK PARÇASI:
- Parça: {music.get('title', '')}
- Sanatçı: {music.get('artists', '')}
- Albüm: {music.get('album', '')}

Kurallar: günün atmosferini yansıt, eseri ve müziği birbirine bağla, 4-6 cümle olsun, tırnak işareti kullanma, SADECE küratör metnini yaz."""
    for attempt in range(3):
        try:
            r = client.models.generate_content(
                model=MODEL_NAME, contents=prompt,
                config=types.GenerateContentConfig(temperature=0.8, max_output_tokens=8192),
            )
            text = (r.text or "").strip()
            if len(text) < 200:
                time.sleep(15)
                continue
            if text[-1] not in ".!?…":
                cut = max(text.rfind("."), text.rfind("!"), text.rfind("?"))
                if cut > 80:
                    text = text[:cut + 1]
            return text
        except Exception as e:
            print(f"   ⚠️  Küratör metni hatası: {str(e)[:80]}")
            time.sleep(20)
    return None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--date", required=True, help="YYYY-MM-DD")
    p.add_argument("--skip-push", action="store_true")
    args = p.parse_args()

    path = ARCHIVE_DIR / f"{args.date}.json"
    if not path.exists():
        print(f"❌ {path} bulunamadı")
        sys.exit(1)

    day = json.loads(path.read_text(encoding="utf-8"))
    old = day.get("artwork") or {}
    print(f"📅 {args.date}")
    print(f"   Mevcut eser: {old.get('title')} — {old.get('artist')} (verified={old.get('verified')}, görsel={'var' if old.get('image_url') else 'YOK'})")

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        print("❌ GEMINI_API_KEY bulunamadı")
        sys.exit(1)
    client = genai.Client(api_key=api_key)

    analysis = make_analysis(day)
    history_artworks, _ = load_recent_history()
    # Günün kendi (bozuk) eseri de arşivde olduğundan otomatik dışlanır
    history_block = format_history_block(history_artworks, [])

    selected, page, rejected, source = None, None, [], "gemini"

    # 1) Gemini'den aday listesi (tek tur)
    print(f"\n{'='*60}")
    print(f"🔄 O günün ruhuna göre {CANDIDATES_PER_ROUND} aday isteniyor")
    print(f"{'='*60}")
    result = {}
    try:
        result = call_gemini_with_retry(client, build_candidates_prompt(analysis, history_block, rejected))
    except Exception as e:
        print(f"⚠️  Gemini aday turu başarısız: {e}")

    for cand in (result.get("candidates") or [])[:CANDIDATES_PER_ROUND]:
        if not isinstance(cand, dict):
            continue
        t, a = cand.get("title", ""), cand.get("artist", "")
        if not t or not a:
            continue
        print(f"\n🎨 Aday: '{t}' - {a}")
        if is_in_history(t, a, history_artworks):
            print("   ⚠️  Arşivde zaten var, atlanıyor")
            continue
        page = find_artwork_page_strict(t, a)
        if page:
            print(f"   ✓ DOĞRULANDI: {page['page_url']}")
            selected = cand
            break
        print("   ✗ Wikipedia'da bulunamadı")
        page = None

    # 2) Yedek havuz
    if not selected:
        print(f"\n🛟 Yedek havuzdan seçiliyor...")
        pool = list(FALLBACK_ARTWORKS)
        random.shuffle(pool)
        for (t, a, y, form) in pool:
            if is_in_history(t, a, history_artworks):
                continue
            page = find_artwork_page_strict(t, a)
            if not page:
                continue
            print(f"   ✓ DOĞRULANDI: '{t}' - {a}")
            desc = generate_fallback_description(client, analysis, t, a, y, page)
            selected = {"title": t, "artist": a, "year": y, "form": form,
                        "medium": "", "location": "",
                        "description": desc or (page.get("extract") or "")[:300]}
            source = "fallback_pool"
            break

    if not (selected and page):
        print("❌ Doğrulanmış eser bulunamadı, dosyaya dokunulmadı")
        sys.exit(1)

    artist_page = find_artist_page(selected.get("artist", ""))

    day["artwork"] = {
        "title": page.get("title") or selected.get("title"),
        "artist": selected.get("artist"),
        "year": selected.get("year"),
        "form": selected.get("form"),
        "medium": selected.get("medium"),
        "location": selected.get("location"),
        "description": selected.get("description"),
        "verified": True,
        "wikipedia_url": page.get("page_url"),
        "wikipedia_extract": page.get("extract"),
        "image_url": page.get("originalimage"),
        "artist_wikipedia_url": artist_page.get("page_url") if artist_page else None,
    }

    music = day.get("music") or {}
    new_cs = regen_curator(client, analysis, day["artwork"], music)
    if new_cs:
        day["curator_statement"] = new_cs
        print(f"\n📝 Küratör metni yeniden yazıldı ({len(new_cs)} karakter)")
    else:
        print("\n⚠️  Küratör metni yenilenemedi — ESKİSİ KALDI, eski esere atıf içerebilir!")

    path.write_text(json.dumps(day, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n💾 Güncellendi: {path}")
    print(f"   Yeni eser: {day['artwork']['title']} — {day['artwork']['artist']} (kaynak: {source})")

    if args.skip_push:
        print("⏭  Push atlandı (--skip-push)")
        return

    rel = str(path)
    subprocess.run(["git", "add", rel])
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        print("ℹ️  Değişiklik yok, push atlandı")
        return
    subprocess.run(["git", "commit", "-m", f"Fix artwork: {args.date}"])
    subprocess.run(["git", "-c", "rebase.autostash=true", "pull", "--rebase", "origin", "main"])
    push = subprocess.run(["git", "push", "origin", "main"], capture_output=True, text=True)
    if push.returncode == 0:
        print("✓ Push başarılı")
    else:
        print(f"❌ Push başarısız: {push.stderr.strip()[:200]}")


if __name__ == "__main__":
    main()
