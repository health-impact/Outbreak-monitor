#!/usr/bin/env python3
"""محرك حساب مؤشرات الخطر العابر للحدود — منظومة رصد (RASAD).

التشغيل من جذر المستودع:  python -m ews.pipeline
الناتج: data/risk_data.json

مصادر البيانات المنفّذة فعلياً:
  1) Open-Meteo      : الطقس اللحظي عند إحداثيات كل قطاع (بدون مفتاح).
  2) WHO DON         : إشعارات تفشي الأمراض من منظمة الصحة العالمية.
  3) epi_manual.json : أرقام حالات يدخلها المستخدم (اختياري).

ملاحظة: لا يوجد مصدر مجاني موثوق لحالات آخر 14 يوماً لهذه الدول عبر API،
لذلك إن لم تتوفر بيانات وبائية يُعلَّم القطاع بـ confidence = "none".
"""
import json
import math
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

try:
    from . import events as ev
    from . import stats as stt
except ImportError:  # التشغيل كملف مباشر
    import events as ev
    import stats as stt

def find_root():
    """يحدد جذر المستودع حتى لو وُضع الملف في غير مكانه المعتاد."""
    here = Path(__file__).resolve().parent
    for c in (Path.cwd(), here.parent, here):
        if (c / "ews" / "config.json").exists() or (c / "config.json").exists() or (c / "data").is_dir():
            return c
    return Path.cwd()


ROOT = find_root()
CONFIG_PATH = next((c for c in (ROOT / "ews" / "config.json", ROOT / "config.json") if c.exists()), ROOT / "ews" / "config.json")
MANUAL_PATH = ROOT / "data" / "epi_manual.json"
OUT_PATH = ROOT / "data" / "risk_data.json"
HISTORY_PATH = ROOT / "data" / "history.json"
EVENTS_PATH = ROOT / "data" / "events.json"
STATS_PATH = ROOT / "data" / "stats.json"
BASELINE_PATH = ROOT / "ews" / "baseline.json"
REGISTRY_PATH = next((c for c in (ROOT / "ews" / "registry.json", ROOT / "registry.json") if c.exists()), ROOT / "ews" / "registry.json")

HEADERS = {"User-Agent": "RASAD-EWS/1.0"}
TIMEOUT = 25
NOW = datetime.now(timezone.utc)

LEVEL_LABEL = {"green": "GREEN", "yellow": "YELLOW", "orange": "ORANGE", "red": "RED"}
DIRECTIVE = {
    "green": "مواصلة الرصد الروتيني وتسجيل القادمين عبر المنافذ.",
    "yellow": "تفعيل الرصد النشط وفحص الوافدين فوراً، وتأمين المخزون الوقائي بمستشفى القطاع.",
    "orange": "تطبيق الفحص الإجباري للعابرين وتفعيل غرف العزل والفرز الميداني ورفع جاهزية المستشفيات.",
    "red": "إعلان حالة الطوارئ الصحية ونشر فرق الاستجابة السريعة وتنسيق الحجر الميداني.",
}


# ---------------------------------------------------------------- أدوات
def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def parse_dt(raw):
    if not raw:
        return None
    s = str(raw).strip().replace("Z", "+00:00")
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)  # اقتطاع الكسور الزائدة
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def stamp():
    return NOW.strftime("%Y-%m-%d %H:%M UTC")


# ---------------------------------------------------------------- الموصلات
def http_get_json(url, params=None, attempts=3):
    """طلب GET مع إعادة المحاولة (3 مرات) لتخفيف أعطال الشبكة المؤقتة."""
    last = None
    for i in range(attempts):
        try:
            r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts - 1:
                time.sleep(2 * (i + 1))
    raise last


def fetch_weather(lat, lon):
    j = http_get_json(
        "https://api.open-meteo.com/v1/forecast",
        {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,precipitation",
            "timezone": "UTC",
        },
    )
    c = j["current"]
    return {
        "temp_c": round(float(c["temperature_2m"]), 1),
        "humidity": int(round(float(c["relative_humidity_2m"]))),
        "rain_mm": round(float(c.get("precipitation") or 0), 1),
    }


def fetch_don(limit=100):
    j = http_get_json(
        "https://www.who.int/api/news/diseaseoutbreaknews",
        {"sf_culture": "en", "$orderby": "PublicationDateAndTime desc", "$top": limit},
    )
    items = j.get("value", [])
    out = []
    for it in items:
        title = it.get("Title") or it.get("title") or ""
        dt = parse_dt(it.get("PublicationDateAndTime") or it.get("PublicationDate") or it.get("publicationDate"))
        slug = it.get("UrlName") or it.get("urlName") or ""
        if title and dt:
            out.append({"title": title, "date": dt,
                        "url": ("https://www.who.int/emergencies/disease-outbreak-news/item/" + slug) if slug else ""})
    if not out:
        raise ValueError("لم يرجع المصدر أي عناصر قابلة للقراءة")
    return out


ECDC_URL = "https://www.ecdc.europa.eu/en/public-health-events/2006-EIP-00031"
_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
          "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
ECDC_RX = re.compile(
    r"(?<![A-Za-z])(?<!South )(?P<country>Sudan|Chad|Niger|Egypt|Tunisia|Algeria|Libya)\s*:\s*"
    r"Since (?P<since>\d{1,2} [A-Za-z]+ \d{4}) and as of (?P<asof>\d{1,2} [A-Za-z]+ \d{4}),\s*"
    r"(?P<cases>\d[\d ]*) new cases?"
    r"(?:,\s*including (?P<deaths>[A-Za-z0-9 ]+?) new deaths?)?"
)


def http_get_text(url, attempts=3):
    last = None
    for i in range(attempts):
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            return r.text
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts - 1:
                time.sleep(2 * (i + 1))
    raise last


def _num(s):
    s = (s or "").strip().lower()
    if not s:
        return None
    if s in _WORDS:
        return _WORDS[s]
    s = s.replace(" ", "")
    return int(s) if s.isdigit() else None


def parse_ecdc(html_text):
    """يستخرج أرقام الدول المراقبة من صفحة ECDC الشهرية للكوليرا."""
    import html as htmllib
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", html_text)
    t = re.sub(r"<[^>]+>", " ", t)
    t = htmllib.unescape(t)
    t = re.sub(r"[\u00a0\u202f\u2009]", " ", t)
    t = re.sub(r"\s+", " ", t)
    out = {}
    for m in ECDC_RX.finditer(t):
        try:
            since = datetime.strptime(m.group("since"), "%d %B %Y").replace(tzinfo=timezone.utc)
            asof = datetime.strptime(m.group("asof"), "%d %B %Y").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        cases = _num(m.group("cases"))
        if cases is None:
            continue
        days = max(1, (asof - since).days)
        out[m.group("country")] = {
            "cases": cases,
            "deaths": _num(m.group("deaths")),
            "since": since.date().isoformat(),
            "as_of": asof.date().isoformat(),
            "days": days,
            "cases_14d_eq": int(round(cases * 14 / days)),
            "age_days": (NOW - asof).days,
        }
    if not re.search(r"cholera", t, re.I):
        raise ValueError("الصفحة المُحمَّلة لا تبدو صفحة الكوليرا المتوقعة")
    return out


def fetch_ecdc_cholera():
    return parse_ecdc(http_get_text(ECDC_URL))


# ---------------------------------------------------------------- الحساب
def climate_suitability(kind, w):
    if not w:
        return 0.3
    t, h, rain = w["temp_c"], w["humidity"], w["rain_mm"]
    if kind == "waterborne":
        return clamp(0.6 * clamp((t - 10) / 25) + 0.4 * clamp(rain / 5))
    if kind == "vector":
        if t <= 15 or t >= 40:
            tf = 0.0
        elif t < 22:
            tf = (t - 15) / 7
        elif t <= 32:
            tf = 1.0
        else:
            tf = (40 - t) / 8
        return clamp(tf * (0.5 + 0.5 * clamp(h / 70)))
    if kind == "dry":
        return clamp((70 - h) / 60)
    if kind == "cool":
        return clamp((25 - t) / 20)
    return 0.3


def manual_lookup(manual, sid, code, default_code, stale_days):
    """إدخال يدوي: بصيغة قديمة (للمرض الافتراضي للقطاع) أو بصيغة لكل مرض {"IMM-03": {...}}."""
    sec = ((manual or {}).get("sectors") or {}).get(sid) or {}
    e = None
    if isinstance(sec.get(code), dict):
        e = sec[code]
    elif "cases_14d" in sec and code == default_code:
        e = sec
    if not e:
        return None
    cases = e.get("cases_14d")
    as_of = parse_dt(e.get("as_of"))
    if cases is None or as_of is None:
        return None
    age = (NOW - as_of).days
    return {"cases": float(cases), "cfr": e.get("cfr_percent"), "as_of": as_of.date().isoformat(),
            "fresh": age <= stale_days, "source": e.get("source", "")}


def event_multiplier(events, cid, code, sig, mults):
    """أعلى مضاعف من الأحداث الموثَّقة (رسمية أو مؤكدة بمصدرين) لدولة ومرض."""
    best, n = 1.0, 0
    for e in events:
        if e["country_id"] != cid or e["disease_code"] != code or not e["verified"]:
            continue
        age = max(0, (NOW - e["date"]).days)
        if e["official"]:
            v = mults["official_hot"] if age <= sig["official_hot_days"] else (mults["official_warm"] if age <= sig["official_warm_days"] else 1.0)
        else:
            v = mults["verified_hot"] if age <= sig["verified_hot_days"] else (mults["verified_warm"] if age <= sig["verified_warm_days"] else 1.0)
        if v > 1.0:
            n += 1
        best = max(best, v)
    return best, n


def level_of(score, th):
    if score >= th["red"]:
        return "red"
    if score >= th["orange"]:
        return "orange"
    if score >= th["yellow"]:
        return "yellow"
    return "green"


def build():
    cfg = load_json(CONFIG_PATH)
    if not cfg:
        import os
        print("::error::ews/config.json غير موجود", file=sys.stderr)
        print(f"المسار المتوقع: {CONFIG_PATH}", file=sys.stderr)
        print(f"المجلد الحالي: {Path.cwd()}", file=sys.stderr)
        for base in (ROOT, ROOT / "ews"):
            try:
                print(f"محتويات {base}: {sorted(os.listdir(base))}", file=sys.stderr)
            except OSError:
                print(f"المجلد غير موجود: {base}", file=sys.stderr)
        sys.exit(1)
    reg_file = load_json(REGISTRY_PATH)
    if not reg_file or not reg_file.get("diseases"):
        print("::error::ews/registry.json غير موجود أو فارغ", file=sys.stderr)
        sys.exit(1)
    registry = reg_file["diseases"]
    manual = load_json(MANUAL_PATH, {})
    baseline = (load_json(BASELINE_PATH, {}) or {}).get("countries", {})
    prob = cfg["probability"]
    base_factor = prob["baseline_factor"]
    slope = prob.get("slope", 1.0)
    annualize = prob.get("annualize_14d", 26)
    screening = prob.get("screening_effectiveness", {})
    th = cfg["thresholds"]
    sig = cfg["event_signals"]
    countries = {c["id"]: c for c in cfg["countries"]}

    # --- الموصلات
    don_items, don_err = None, None
    try:
        don_items = fetch_don()
    except Exception as e:  # noqa: BLE001
        don_err = f"{type(e).__name__}: {e}"
        print(f"تحذير: فشل WHO DON — {don_err}", file=sys.stderr)

    ecdc, ecdc_err = None, None
    try:
        ecdc = fetch_ecdc_cholera()
    except Exception as e:  # noqa: BLE001
        ecdc_err = f"{type(e).__name__}: {e}"
        print(f"تحذير: فشل ECDC — {ecdc_err}", file=sys.stderr)

    stats, stats_note, stats_ok = None, "", False
    try:
        stats, stats_note, stats_ok = stt.refresh(cfg, STATS_PATH, NOW)
    except Exception as e:  # noqa: BLE001
        stats_note = f"{type(e).__name__}: {e}"
        print(f"تحذير: فشل جلب إحصاءات WHO — {stats_note}", file=sys.stderr)
    stats_countries = (stats or {}).get("countries", {})

    events, news_status = ev.collect(cfg, registry, NOW, don_items)
    news_ok = any(s["ok"] for s in news_status)

    weather_ok, weather_fail = 0, 0
    manual_fresh = 0
    ecdc_used = 0
    sectors = []

    for s in cfg["sectors"]:
        sid = s["id"]
        try:
            w = fetch_weather(*s["coords"])
            weather_ok += 1
        except Exception as e:  # noqa: BLE001
            w = None
            weather_fail += 1
            print(f"تحذير: فشل الطقس ({sid}) — {type(e).__name__}: {e}", file=sys.stderr)

        mob = s["mobility"]
        scr = screening.get(sid, 0.0)
        sc = stats_countries.get(sid, {})
        pop = (sc.get("population") or {}).get("value")
        found = []
        for code, d in registry.items():
            T = d.get("importability", 0.2)
            if T <= 0:
                continue
            iref = d["ref_incidence"]

            st = (sc.get("diseases") or {}).get(code)       # إحصاء WHO السنوي
            i_stat = st["per100k"] if st and st.get("per100k") is not None else None

            m = manual_lookup(manual, sid, code, s["threat_code"], cfg["manual_stale_days"])
            e = None
            if ecdc and code in cfg.get("ecdc_codes", []):
                e = ecdc.get(s.get("ecdc_name", ""))
                if e and e["age_days"] > cfg.get("ecdc_stale_days", 60):
                    e = None
            i_recent = None
            if pop:
                if m and m["fresh"]:
                    i_recent = m["cases"] / pop * 1e5 * annualize
                if e:
                    i_recent = max(i_recent or 0.0, e["cases_14d_eq"] / pop * 1e5 * annualize)

            mult, ev_n = event_multiplier(events, sid, code, sig, prob["event_multipliers"])
            base_lvl = (baseline.get(sid) or {}).get(code, 0)

            base_i = max(i_stat or 0.0, i_recent or 0.0)
            if base_i > 0:
                i_eff = base_i * mult
                evidence = "recent" if i_recent and i_recent >= (i_stat or 0.0) else "stats"
            elif mult > 1.0:
                i_eff = iref * mult           # حدث موثَّق بلا إحصاء: نفترض مستوى مرجعياً × مضاعف الحدث
                evidence = "events"
            elif st is None and base_lvl:
                i_eff = iref * base_factor.get(str(base_lvl), 0.0)
                evidence = "baseline"
            else:
                continue                       # إحصاء WHO = صفر ولا حدث: لا احتمال
            if i_eff <= 0:
                continue

            r = (i_eff / iref) * mob * T * (1.0 - scr)
            pr = (r ** slope) / (1.0 + r ** slope)
            score = round(100 * pr, 1)
            if evidence == "baseline":
                score = min(score, th["yellow"] - 0.1)

            clim = climate_suitability(d["climate"], w)
            found.append({
                "code": code, "name": d["ar"], "score": score, "evidence": evidence, "events": ev_n,
                "incidence_eff": round(i_eff, 2), "importability": T, "event_multiplier": mult,
                "severity": d["severity"], "climate_suitability": round(clim, 2),
                "stat": ({"cases": st["cases"], "year": st["year"], "per100k": st.get("per100k")} if st else None),
                "_m": m, "_e": e,
            })
            if m and m["fresh"]:
                manual_fresh += 1
            if e:
                ecdc_used += 1

        found.sort(key=lambda x: -x["score"])
        top = found[0] if found else None
        if top:
            code = top["code"]
            score = top["score"]
            confidence = {"recent": "high", "stats": "medium", "events": "medium", "baseline": "baseline"}[top["evidence"]]
            m, e = top["_m"], top["_e"]
            epi = {
                "cases_14d": int(m["cases"]) if m and m["fresh"] else (e["cases_14d_eq"] if e else None),
                "cfr_percent": m["cfr"] if m and m["fresh"] else (
                    round(100 * e["deaths"] / e["cases"], 1) if e and e["deaths"] is not None and e["cases"] else None),
                "as_of": m["as_of"] if m and m["fresh"] else (e["as_of"] if e else None),
                "window": ({"cases": e["cases"], "deaths": e["deaths"], "since": e["since"], "as_of": e["as_of"]} if e else None),
                "annual": top["stat"], "incidence_eff_per100k": top["incidence_eff"], "importability": top["importability"],
                "event_multiplier": top["event_multiplier"], "climate_suitability": top["climate_suitability"],
                "severity": top["severity"], "mobility": mob, "evidence": top["evidence"], "events": top["events"],
            }
        else:
            code = s["threat_code"]
            score = 0.0
            confidence = "none"
            d0 = registry[code]
            epi = {"cases_14d": None, "cfr_percent": None, "as_of": None, "window": None, "annual": None,
                   "incidence_eff_per100k": 0.0, "importability": d0.get("importability"), "event_multiplier": 1.0,
                   "climate_suitability": round(climate_suitability(d0["climate"], w), 2),
                   "severity": d0["severity"], "mobility": mob, "evidence": "none", "events": 0}

        latest = next((x for x in events if x["country_id"] == sid), None)
        latest_out = ({"title": latest["title"], "source": latest["source"], "url": latest["url"],
                       "date": latest["date"].isoformat(), "verified": latest["verified"],
                       "disease": registry[latest["disease_code"]]["ar"]} if latest else None)
        verified_recent = sum(1 for e in events if e["country_id"] == sid and e["verified"] and (NOW - e["date"]).days <= 30)
        sectors.append({
            "id": sid, "name": s["name"], "ports": s["ports"], "municipalities": s["municipalities"],
            "threat": f"{registry[code]['ar']} ({code})", "threat_code": code,
            "score": score, "level": level_of(score, th), "confidence": confidence,
            "coords": s["coords"], "weather": w, "epi": epi,
            "diseases": [{k: v for k, v in x.items() if not k.startswith("_")} for x in found[:3]],
            "verified_events_30d": verified_recent,
            "latest_event": latest_out,
            "stat": (found[0]["stat"] if found else None),
        })

    # لا نكتب ملفاً بلا أي مصدر يعمل
    if weather_ok == 0 and don_items is None and ecdc is None and not news_ok and manual_fresh == 0:
        print("::error::فشلت كل المصادر ولا توجد بيانات يدوية حديثة — لن يُكتب ملف جديد", file=sys.stderr)
        sys.exit(1)

    sectors.sort(key=lambda x: -x["score"])
    national = round(sum(x["score"] for x in sectors) / len(sectors), 1)
    top = sectors[0]

    lines = [
        "🚨 بلاغ عاجل لإدارة الرصد والاستجابة السريعة:",
        f"المرض: {top['threat']}",
        f"القطاع: {top['name']}",
        f"المنافذ المستهدفة: {top['ports']}",
        "البلديات المهددة: " + "، ".join(top["municipalities"]),
        f"احتمال دخول المرض إلى ليبيا (نموذجي): {top['score']}% (المستوى: {LEVEL_LABEL[top['level']]})",
    ]
    if len(top.get("diseases", [])) > 1:
        lines.append("أمراض أخرى مرصودة: " + "، ".join(f"{x['name']} ({x['score']}%)" for x in top["diseases"][1:]))
    if top["weather"]:
        lines.append(f"الطقس الميداني بالمنفذ: {top['weather']['temp_c']}°C، رطوبة {top['weather']['humidity']}%")
    if top["confidence"] == "none":
        lines.append("تنبيه: لا توجد بيانات وبائية حديثة لهذا القطاع؛ المؤشر لا يعني غياب الخطر.")
    elif top["confidence"] == "baseline":
        lines.append("تنبيه: لا إحصاءات ولا أخبار موثَّقة حديثة لهذا القطاع؛ القيمة خط أساس بنيوي ولا تعكس نشاطاً حالياً.")
    lines.append("التوجيه: " + DIRECTIVE[top["level"]])

    nver = sum(1 for e in events if e["verified"])
    sources = [
        {"name": "Open-Meteo", "status": "ok" if weather_ok else "error", "last_sync": stamp(),
         "note": f"{weather_ok}/{weather_ok + weather_fail} قطاعات"},
        {"name": "WHO DON", "status": "ok" if don_items is not None else "error", "last_sync": stamp(),
         "note": don_err or f"{len(don_items)} إشعاراً"},
        {"name": "ECDC (كوليرا)", "status": "ok" if ecdc is not None else "error", "last_sync": stamp(),
         "note": ecdc_err or f"{ecdc_used} حالات بأرقام حديثة"},
    ]
    sources.append({"name": "WHO GHO (إحصاءات سنوية)", "status": "ok" if stats_ok else "error", "last_sync": stamp(),
                    "note": stats_note or "غير متاح"})
    for ns in news_status:
        sources.append({"name": ns["name"], "status": "ok" if ns["ok"] else "error", "last_sync": stamp(), "note": ns["note"]})
    sources.append({"name": "إدخال يدوي", "status": "ok" if manual_fresh else "error", "last_sync": stamp(),
                    "note": f"{manual_fresh} إدخالات حديثة"})

    methodology = [
        "الرقم هو احتمال نموذجي نسبي لدخول المرض إلى ليبيا عبر القطاع، وليس احتمالاً وبائياً مُعايَراً مطلقاً ولا يعني وجود حالة.",
        "الاحتمال = r/(1+r) حيث r = (الإصابة الفعلية في بلد المصدر ÷ الإصابة المرجعية للمرض) × التنقّل عبر الحدود × قابلية استيراد المرض × (1 − فعالية الفحص الحدودي).",
        "الإصابة الفعلية (لكل 100 ألف سنوياً): الأعلى من (إحصاء WHO GHO السنوي للدولة، أو أرقام حديثة يدوية/ECDC محوَّلة لمعدل سنوي)، مضروباً في مضاعف الأحداث الموثَّقة (رسمي 3.0 أو 1.5، مؤكد بمصدرين 2.0 أو 1.3 حسب الحداثة).",
        "إحصاءات WHO GHO سنوية وتتأخر عادةً سنة أو أكثر، فتُعدَّل بالأحداث الحديثة. سكان الدول من البنك الدولي.",
        "حدث موثَّق بلا إحصاء يُفترض له المستوى المرجعي × مضاعف الحدث. وبلا إحصاء ولا حدث يُستخدم خط أساس بنيوي (ews/baseline.json) لا يتجاوز المستوى الأخضر.",
        "الحدث الموثَّق = من مصدر رسمي، أو مؤكد من مصدرين مستقلين على الأقل لنفس الدولة والمرض (وليس اعتماداً من جهة صحية). الأخبار غير المؤكدة تُعرض ولا تدخل في الحساب.",
        "المؤشر العام = متوسط احتمالات القطاعات الست. التنقّل وقابلية الاستيراد والإصابات المرجعية جداول مبدئية قيد المعايرة (ews/config.json و ews/registry.json).",
        "المستويات: أقل من %d رصد روتيني، %d–%d تنبيه مبكر، %d–%d تأهب مرتفع، %d فأكثر طوارئ قصوى."
        % (th["yellow"], th["yellow"], th["orange"] - 1, th["orange"], th["red"] - 1, th["red"]),
    ]

    store = cfg.get("news", {}).get("store_items", 80)
    ev_out = []
    for e in events[:store]:
        c = countries.get(e["country_id"], {})
        ev_out.append({
            "id": e["id"], "date": e["date"].isoformat(), "country_id": e["country_id"], "country": c.get("ar", e["country_id"]),
            "role": c.get("role", ""), "disease_code": e["disease_code"], "disease": registry[e["disease_code"]]["ar"],
            "tier": registry[e["disease_code"]]["tier"], "title": e["title"], "source": e["source"], "url": e["url"],
            "official": e["official"], "sources_count": e["sources_count"], "verified": e["verified"],
        })

    return {
        "updated_at": NOW.isoformat(),
        "national_score": national,
        "national_max": {"id": top["id"], "score": top["score"]},
        "events_summary": {"total": len(events), "verified": nver},
        "methodology": methodology,
        "sources": sources,
        "sectors": sectors,
        "flash_report": "\n".join(lines),
    }, ev_out


def update_history(data, keep_days=120):
    """يحفظ لقطة يومية (آخر تشغيل في اليوم) لرسم اتجاه المؤشر."""
    h = load_json(HISTORY_PATH, {}) or {}
    daily = [d for d in h.get("daily", []) if isinstance(d, dict) and d.get("date")]
    today = NOW.date().isoformat()
    entry = {
        "date": today,
        "national": data["national_score"],
        "max": data["national_max"]["score"],
        "max_id": data["national_max"]["id"],
        "sectors": {s["id"]: s["score"] for s in data["sectors"]},
    }
    daily = [d for d in daily if d["date"] != today] + [entry]
    daily.sort(key=lambda d: d["date"])
    daily = daily[-keep_days:]
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump({"daily": daily}, f, ensure_ascii=False, indent=1)
        f.write("\n")


def main():
    data, ev_out = build()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with open(EVENTS_PATH, "w", encoding="utf-8") as f:
        json.dump({"updated_at": data["updated_at"], "events": ev_out}, f, ensure_ascii=False, indent=1)
        f.write("\n")
    update_history(data)
    print(f"تم: {OUT_PATH} — المؤشر العام {data['national_score']}% — أعلى قطاع {data['sectors'][0]['id']} "
          f"— أحداث: {data['events_summary']['total']} (موثَّقة {data['events_summary']['verified']})")


if __name__ == "__main__":
    main()
