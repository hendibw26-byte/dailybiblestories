"""Daily pipeline: pick story -> write script -> narrate (Riko) -> animate -> publish.

Usage:
  python main.py                 # full daily run (needs GEMINI_API_KEY, META_* and YT_* secrets)
  python main.py --dry-run       # everything except publishing
  python main.py --check         # verify Gemini key + voice, Meta and YouTube connections
  python main.py --mock          # offline test: sample script + silent/sample audio, no API calls
"""
import argparse, datetime as dt, json, os, sys, traceback
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(ROOT, "state", "progress.json")
STORIES = os.path.join(ROOT, "data", "stories.json")


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"next_index": 0, "history": []}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    json.dump(st, open(STATE, "w"), ensure_ascii=False, indent=2)


def _book(ref):
    import re
    return re.split(r"\s+\d", ref.strip())[0].strip()


NT_BOOKS = ("Matius", "Markus", "Lukas", "Yohanes", "Kisah Para Rasul", "Roma", "1 Korintus", "2 Korintus", "Galatia",
            "Efesus", "Filipi", "Kolose", "1 Tesalonika", "2 Tesalonika", "1 Timotius", "2 Timotius", "Titus", "Filemon",
            "Ibrani", "Yakobus", "1 Petrus", "2 Petrus", "1 Yohanes", "2 Yohanes", "3 Yohanes", "Yudas", "Wahyu")


def posted_indexes(st, stories):
    done = set()
    for h in st["history"]:
        if "index" in h:
            done.add(h["index"])
        else:  # older entries: match by Bible reference or title
            for i, s in enumerate(stories):
                if s["reference"] == h.get("reference") or s["title"] == h.get("title"):
                    done.add(i)
    return done


def pick_story(st, stories, today):
    """Random story each day, from across the whole Bible: never repeats until all are used,
    avoids the books of the last 6 posts, and alternates Old and New Testament."""
    import random
    done = posted_indexes(st, stories)
    left = [i for i in range(len(stories)) if i not in done] or list(range(len(stories)))
    recent = [h.get("reference", "") for h in st["history"][-6:]]
    recent_books = {_book(r) for r in recent}
    last_nt = bool(recent) and _book(recent[-1]) in NT_BOOKS
    rnd = random.Random(today)
    def ok(i, strict):
        b = _book(stories[i]["reference"])
        if b in recent_books:
            return False
        return (b in NT_BOOKS) != last_nt if strict else True
    for strict in (True, False):
        pool = [i for i in left if ok(i, strict)]
        if pool:
            return rnd.choice(pool)
    return rnd.choice(left)


def silent_voice(text, path, wps=2.4):
    import subprocess, re
    secs = max(2.0, len(re.sub(r"<[^>]+>", "", text).split()) / wps)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=220:duration={secs:.2f}",
                    "-af", "volume=0.6", "-ar", "24000", "-ac", "1", path], check=True)
    return path


def check():
    import tts, publish
    ok = True
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        print("❌ GEMINI_API_KEY belum diisi"); ok = False
    else:
        try:
            v = tts.list_voices(key, search=os.environ.get("TTS_VOICE", "Riko"))
            names = [x.get("name") or x.get("displayName") or x.get("voice") for x in v.get("voices", [])]
            print("✅ Gemini API key valid. Suara yang cocok:", names[:10])
        except Exception as e:
            print("⚠️  Tidak bisa membaca daftar suara:", e)
        try:
            tts.synth("Halo, ini tes suara untuk kanal Kisah Alkitab.", "/tmp/check_voice.wav", key)
            print("✅ TTS berhasil dengan suara", os.environ.get("TTS_VOICE", "Riko"))
        except Exception as e:
            print("❌ TTS gagal:", e); ok = False
    ok &= publish.check_connections()
    return ok


def run(dry_run=False, mock=False, story_index=None, mock_audio_dir=None):
    import script_gen, assemble
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).strftime("%Y-%m-%d")
    out_dir = os.path.join(ROOT, "output", today)
    os.makedirs(out_dir, exist_ok=True)
    st = load_state()
    stories = json.load(open(STORIES))
    idx = pick_story(st, stories, today) if story_index is None else int(story_index)
    story = stories[idx % len(stories)]
    print(f"📖 Kisah #{idx + 1}: {story['title']} ({story['reference']})")
    if not dry_run and not mock and any(h.get("date") == today for h in st["history"]):
        print(f"✅ Hari ini ({today}) sudah ada video yang diposting. Dilewati supaya tidak dobel.")
        return None
    key = os.environ.get("GEMINI_API_KEY", "")
    result = None
    for attempt in range(3):
        pre = os.path.join(ROOT, "data", "scripts", f"{idx + 1:03d}.json")
        if attempt == 0 and not mock and os.path.exists(pre):
            script = script_gen.normalize(json.load(open(pre)))
            print("📄 Memakai naskah siap pakai:", os.path.relpath(pre, ROOT))
        elif mock:
            script = script_gen.normalize(json.load(open(os.environ.get("MOCK_SCRIPT", os.path.join(ROOT, "samples", "sample_script.json")))))
        else:
            script = script_gen.generate(story, key, [h["title"] for h in st["history"]],
                                         max_words=105 if attempt else 115)
        json.dump(script, open(os.path.join(out_dir, "script.json"), "w"), ensure_ascii=False, indent=2)
        print("📝 Naskah:", script["title"], "-", script_gen.word_count(script), "kata")
        if mock:
            voices = []
            for i, sc in enumerate(script["scenes"]):
                p = os.path.join(out_dir, f"voice_{i + 1}.wav")
                src = os.path.join(mock_audio_dir, f"s{i + 1}.wav") if mock_audio_dir else None
                voices.append(src if src and os.path.exists(src) else silent_voice(sc["narration"], p))
        else:
            import tts
            voices = tts.narrate_all(script, out_dir, key)
        print("🎙️  Narasi selesai")
        slug = f"kisah-{today}"
        try:
            result = assemble.build(script, voices, out_dir, final_name=f"{slug}.mp4", seed=idx)
            break
        except ValueError as e:
            if mock or os.path.exists(pre):
                # never throw away a hand-written script (and never spend TTS quota twice on it)
                raise RuntimeError(f"{e}. Naskah {os.path.basename(pre)} perlu dipersingkat, atau naikkan variable MAX_TEMPO.")
            print("⚠️ ", e, "- naskah akan dipersingkat")
    if result is None:
        raise RuntimeError("Video stays longer than 60 seconds after 3 attempts")
    print(f"🎬 Video: {result['path']} ({result['duration']} detik, tempo x{result['tempo']})")
    report = dict(date=today, story=story, script_title=script["title"], video=result)
    if not dry_run and not mock:
        import publish
        report["publish"] = publish.publish_all(script, result["path"], f"kisah-{today}")
        print("📤 Hasil posting:", json.dumps(report["publish"], ensure_ascii=False, indent=2))
        publish.post_report(publish.build_report(script, report["publish"], today, result["duration"]))
        st["next_index"] = idx + 1
        st["history"].append({"date": today, "index": idx, "title": script["title"], "reference": script["reference"],
                              **_ig_fields(report["publish"], script)})
        st["history"] = st["history"][-200:]
        save_state(st)
        errors = _hard_errors(report["publish"])
        if errors:
            json.dump(report, open(os.path.join(out_dir, "report.json"), "w"), ensure_ascii=False, indent=2)
            raise RuntimeError(f"Posting gagal di: {', '.join(errors)}")
    json.dump(report, open(os.path.join(out_dir, "report.json"), "w"), ensure_ascii=False, indent=2)
    return report


def _ig_fields(res, script):
    """Remember whether Instagram worked, so a later run can retry it automatically."""
    r = res.get("instagram")
    if r is None:
        return {}
    if isinstance(r, str) and r.startswith("ERROR"):
        import publish
        return {"ig": "gagal", "ig_caption": publish.build_texts(script)["instagram"], "ig_tries": 1}
    return {"ig": "ok"}


def _hard_errors(res):
    """Instagram alone failing is retried automatically later; anything else is a real failure now."""
    errs = [p for p, r in res.items() if isinstance(r, str) and r.startswith("ERROR")]
    if errs == ["instagram"]:
        print("⏳ Instagram gagal sekarang. Akan dicoba ulang otomatis jam 22.30 WIB dan 09.00 WIB besok.")
        return []
    return errs


def retry_instagram():
    """Scheduled later in the day: posts to Instagram any recent video whose Instagram upload failed."""
    import publish, subprocess, glob
    st = load_state()
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=7)))
    recent = {(now - dt.timedelta(days=d)).strftime("%Y-%m-%d") for d in range(2)}
    todo = [h for h in st["history"] if h.get("ig") == "gagal" and h.get("date") in recent and h.get("ig_tries", 1) < 4]
    if not todo:
        print("✅ Tidak ada posting Instagram yang perlu diulang.")
        return
    os.environ["PLATFORMS"] = "instagram"
    os.environ["SKIP_RELEASE"] = "1"
    os.environ["POST_NOW"] = "1"
    still = []
    for h in todo:
        tag = f"kisah-{h['date']}"
        d = os.path.join(ROOT, "ig_retry", h["date"])
        os.makedirs(d, exist_ok=True)
        subprocess.run(["gh", "release", "download", tag, "--repo", os.environ["GITHUB_REPOSITORY"], "--pattern", "*.mp4",
                        "--dir", d, "--clobber"], check=True)
        vids = [v for v in glob.glob(os.path.join(d, "*.mp4")) if not v.endswith("_ig.mp4")]
        if not h.get("ig_caption"):  # older entries: reuse the caption written in the release notes
            try:
                body = subprocess.run(["gh", "release", "view", tag, "--repo", os.environ["GITHUB_REPOSITORY"], "--json", "body",
                                       "--jq", ".body"], check=True, capture_output=True, text=True).stdout
                if "```" in body:
                    h["ig_caption"] = body.split("```")[1].strip()
            except Exception:
                pass
        print(f"🔁 Ulang Instagram: {h['title']} ({h['date']})")
        try:
            r = publish.instagram_reel(vids[0], h.get("ig_caption") or h["title"])
            h["ig"] = "ok"
            h.pop("ig_caption", None)
            msg = f"### {h['date']} · {h['title']} · Instagram ✅ berhasil diposting ulang otomatis"
            print("✅ instagram: berhasil")
        except Exception as e:
            h["ig_tries"] = h.get("ig_tries", 1) + 1
            still.append(h["title"])
            last = h["ig_tries"] >= 4
            msg = (f"### {h['date']} · {h['title']} · Instagram ❌ masih gagal "
                   + ("(sudah 3 kali dicoba, silakan upload manual dari Releases)" if last else "(akan dicoba lagi otomatis)")
                   + f"\n\n`{str(e)[:300]}`")
            print("❌ instagram:", e)
        publish.post_report(msg)
    save_state(st)
    if still and all(h.get("ig_tries", 1) >= 4 for h in todo if h["title"] in still):
        raise RuntimeError("Instagram masih gagal setelah beberapa kali dicoba: " + ", ".join(still))


def post_existing(src_dir):
    """Publish a video that an earlier run (e.g. a dry-run) already made: no new script, no TTS quota used."""
    import glob, publish, script_gen
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).strftime("%Y-%m-%d")
    st = load_state()
    repost = os.environ.get("REPOST_PLATFORMS", "").strip()
    if repost:   # post again only to the platforms that failed; story counter is not advanced
        os.environ["PLATFORMS"] = repost
        os.environ["SKIP_RELEASE"] = "1"
        print(f"🔁 Posting ulang hanya ke: {repost}")
    elif any(h.get("date") == today for h in st["history"]):
        print(f"✅ Hari ini ({today}) sudah ada video yang diposting. Dilewati.")
        return None
    vids = sorted(glob.glob(os.path.join(src_dir, "**", "*.mp4"), recursive=True))
    scripts = sorted(glob.glob(os.path.join(src_dir, "**", "script.json"), recursive=True))
    if not vids or not scripts:
        raise RuntimeError(f"Video atau script.json tidak ditemukan di hasil run tersebut ({src_dir}).")
    video, script = vids[-1], script_gen.normalize(json.load(open(scripts[-1])))
    print(f"🎬 Memakai video yang sudah jadi: {os.path.basename(video)} ({script['title']})")
    res = publish.publish_all(script, video, f"kisah-{today}")
    print("📤 Hasil posting:", json.dumps(res, ensure_ascii=False, indent=2))
    import subprocess
    d = float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video]))
    publish.post_report(publish.build_report(script, res, today, d))
    if repost and any(h.get("date") == today for h in st["history"]):
        errors = [p for p, r in res.items() if isinstance(r, str) and r.startswith("ERROR")]
        if errors:
            raise RuntimeError(f"Posting gagal di: {', '.join(errors)}")
        return res
    st["next_index"] = st["next_index"] + 1
    st["history"].append({"date": today, "title": script["title"], "reference": script["reference"], **_ig_fields(res, script)})
    st["history"] = st["history"][-200:]
    save_state(st)
    errors = _hard_errors(res)
    if errors:
        raise RuntimeError(f"Posting gagal di: {', '.join(errors)}")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--mock", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--story-index", default=None)
    ap.add_argument("--mock-audio-dir", default=None)
    ap.add_argument("--from-dir", default=None)
    ap.add_argument("--test-ig", action="store_true")
    ap.add_argument("--retry-ig", action="store_true")
    a = ap.parse_args()
    if a.retry_ig:
        retry_instagram()
        sys.exit(0)
    if a.test_ig:
        import publish
        publish.instagram_diagnose()
        sys.exit(0)
    if a.from_dir:
        post_existing(a.from_dir)
        sys.exit(0)
    if a.check:
        sys.exit(0 if check() else 1)
    dry = a.dry_run or os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
    si = a.story_index if a.story_index not in (None, "") else None
    run(dry_run=dry, mock=a.mock, story_index=si, mock_audio_dir=a.mock_audio_dir)
