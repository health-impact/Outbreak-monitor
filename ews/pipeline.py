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
        if title and dt:
            out.append({"title": title, "date": dt})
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


def don_signal(don_items, country_regex, keywords, hot_days, warm_days):
    """يرجع (قيمة الإشارة، عدد التطابقات) من إشعارات WHO DON."""
    if not don_items:
        return 0.0, 0
    rx = re.compile(country_regex)
    kws = [k.lower() for k in keywords]
    best_age = None
    matches = 0
    for it in don_items:
        title = it["title"]
        if rx.search(title) and any(k in title.lower() for k in kws):
            matches += 1
            age = (NOW - it["date"]).days
            if best_age is None or age < best_age:
                best_age = age
    if best_age is None:
        return 0.0, 0
    if best_age <= hot_days:
        return 0.8, matches
    if best_age <= warm_days:
        return 0.4, matches
    return 0.0, matches


def manual_entry(manual, sector_id, stale_days):
    e = ((manual or {}).get("sectors") or {}).get(sector_id) or {}
    cases = e.get("cases_14d")
    as_of = parse_dt(e.get("as_of"))
    if cases is None or as_of is None:
        return None
    age = (NOW - as_of).days
    return {
        "cases": float(cases),
        "cfr": e.get("cfr_percent"),
        "as_of": as_of.date().isoformat(),
        "fresh": age <= stale_days,
        "source": e.get("source", ""),
    }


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
    manual = load_json(MANUAL_PATH, {})
    wts = cfg["weights"]
    th = cfg["thresholds"]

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

    weather_ok, weather_fail = 0, 0
    manual_fresh = 0
    ecdc_used = 0
    sectors = []

    for s in cfg["sectors"]:
        dis = cfg["diseases"][s["threat_code"]]

        try:
            w = fetch_weather(*s["coords"])
            weather_ok += 1
        except Exception as e:  # noqa: BLE001
            w = None
            weather_fail += 1
            print(f"تحذير: فشل الطقس ({s['id']}) — {type(e).__name__}: {e}", file=sys.stderr)

        # النشاط الوبائي (الأولوية: يدوي حديث ثم ECDC ثم WHO DON)
        m = manual_entry(manual, s["id"], cfg["manual_stale_days"])
        case_act = 0.0
        if m and m["fresh"]:
            case_act = clamp(math.log1p(m["cases"]) / math.log1p(dis["cases_ref"]))
            manual_fresh += 1

        e = None
        if ecdc and s["threat_code"] in cfg.get("ecdc_codes", []):
            e = ecdc.get(s.get("ecdc_name", ""))
            if e and e["age_days"] > cfg.get("ecdc_stale_days", 60):
                e = None
        ecdc_act = 0.0
        if e:
            ecdc_act = clamp(math.log1p(e["cases_14d_eq"]) / math.log1p(dis["cases_ref"]))
            ecdc_used += 1

        d_sig, d_matches = don_signal(
            don_items, s["country_regex"], dis["keywords"], cfg["don_hot_days"], cfg["don_warm_days"]
        )
        activity = max(case_act, ecdc_act, d_sig)
        if m and m["fresh"]:
            confidence, evidence = "high", "manual"
        elif e:
            confidence, evidence = "medium", "ecdc"
        elif d_sig > 0:
            confidence, evidence = "medium", "who_don"
        else:
            confidence, evidence = "none", "none"

        clim = climate_suitability(dis["climate"], w)
        sev = dis["severity"]
        mob = s["mobility"]
        modifiers = wts["severity"] * sev + wts["climate"] * clim + wts["mobility"] * mob
        score = round(100 * activity * modifiers, 1)
        lvl = level_of(score, th)

        sectors.append({
            "id": s["id"],
            "name": s["name"],
            "ports": s["ports"],
            "municipalities": s["municipalities"],
            "threat": f"{dis['name']} ({s['threat_code']})",
            "threat_code": s["threat_code"],
            "score": score,
            "level": lvl,
            "confidence": confidence,
            "coords": s["coords"],
            "weather": w,
            "epi": {
                "cases_14d": int(m["cases"]) if m else (e["cases_14d_eq"] if e else None),
                "cfr_percent": m["cfr"] if m else (round(100 * e["deaths"] / e["cases"], 1) if e and e["deaths"] is not None and e["cases"] else None),
                "as_of": m["as_of"] if m else (e["as_of"] if e else None),
                "window": ({"cases": e["cases"], "deaths": e["deaths"], "since": e["since"], "as_of": e["as_of"]} if e else None),
                "climate_suitability": round(clim, 2),
                "activity": round(activity, 2),
                "severity": sev,
                "mobility": mob,
                "evidence": evidence,
                "don_matches": d_matches,
            },
        })

    # لا نكتب ملفاً بلا أي مصدر يعمل
    if weather_ok == 0 and don_items is None and ecdc is None and manual_fresh == 0:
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
        f"مؤشر التهديد المحسوب: {top['score']}% (المستوى: {LEVEL_LABEL[top['level']]})",
    ]
    if top["weather"]:
        lines.append(f"الطقس الميداني بالمنفذ: {top['weather']['temp_c']}°C، رطوبة {top['weather']['humidity']}%")
    if top["confidence"] == "none":
        lines.append("تنبيه: لا توجد بيانات وبائية حديثة لهذا القطاع؛ المؤشر لا يعني غياب الخطر.")
    lines.append("التوجيه: " + DIRECTIVE[top["level"]])

    sources = [
        {"name": "Open-Meteo", "status": "ok" if weather_ok else "error", "last_sync": stamp(),
         "note": f"{weather_ok}/{weather_ok + weather_fail} قطاعات"},
        {"name": "WHO DON", "status": "ok" if don_items is not None else "error", "last_sync": stamp(),
         "note": don_err or f"{len(don_items)} إشعاراً"},
        {"name": "ECDC (كوليرا)", "status": "ok" if ecdc is not None else "error", "last_sync": stamp(),
         "note": ecdc_err or f"{ecdc_used} قطاعات بأرقام حديثة"},
        {"name": "إدخال يدوي", "status": "ok" if manual_fresh else "error", "last_sync": stamp(),
         "note": f"{manual_fresh} قطاعات بأرقام حديثة"},
    ]

    methodology = [
        "المؤشر العام = المتوسط الحسابي لمؤشرات القطاعات الست؛ ويُعرض أعلى قطاع بجانبه.",
        "مؤشر القطاع = 100 × النشاط الوبائي × (%.2f×شدة المرض + %.2f×الملاءمة المناخية + %.2f×حركة العبور)."
        % (wts["severity"], wts["climate"], wts["mobility"]),
        "النشاط الوبائي: من أرقام الحالات المدخلة يدوياً (إن كانت أحدث من %d يوماً)، أو من إشعارات WHO DON عن الدولة والمرض "
        "(%d يوماً = 0.8، %d يوماً = 0.4)، والأعلى منهما. غياب الإشعارات لا يعني غياب الخطر، ويُعلَّم القطاع بلا بيانات."
        % (cfg["manual_stale_days"], cfg["don_hot_days"], cfg["don_warm_days"]),
        "أرقام الكوليرا من التحديث الشهري لـ ECDC (تُحوَّل إلى معدل 14 يوماً، وتُهمل إن كانت أقدم من %d يوماً)."
        % cfg.get("ecdc_stale_days", 60),
        "الطقس من Open-Meteo. جداول الشدة وحركة العبور مبدئية وقيد المعايرة.",
        "المستويات: أقل من %d رصد روتيني، %d–%d تنبيه مبكر، %d–%d تأهب مرتفع، %d فأكثر طوارئ قصوى."
        % (th["yellow"], th["yellow"], th["orange"] - 1, th["orange"], th["red"] - 1, th["red"]),
    ]

    return {
        "updated_at": NOW.isoformat(),
        "national_score": national,
        "national_max": {"id": top["id"], "score": top["score"]},
        "methodology": methodology,
        "sources": sources,
        "sectors": sectors,
        "flash_report": "\n".join(lines),
    }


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
    data = build()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    update_history(data)
    print(f"تم: {OUT_PATH} — المؤشر العام {data['national_score']}% — أعلى قطاع {data['sectors'][0]['id']}")


if __name__ == "__main__":
    main()
