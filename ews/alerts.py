#!/usr/bin/env python3
"""تنبيهات منظومة رصد — تيليغرام والبريد الإلكتروني.

التشغيل بعد المحرك:  python -m ews.alerts

القواعد:
  - لا يُرسَل تنبيه إلا عند ارتفاع مستوى قطاع (مثلاً أخضر ← أصفر) وبلوغه الحد الأدنى min_level.
  - فترة تهدئة (cooldown) لكل قطاع لمنع التكرار.
  - أول تشغيل يهيّئ الحالة بصمت (بدون إرسال) لتفادي موجة تنبيهات قديمة.
  - لا إرسال إذا كانت البيانات أقدم من max_data_age_hours.
  - mode = "dry_run" يطبع الرسالة فقط. وبدون أسرار الاتصال لا يُرسَل شيء.

الأسرار (GitHub → Settings → Secrets and variables → Actions):
  تيليغرام: TELEGRAM_BOT_TOKEN , TELEGRAM_CHAT_ID (عدة معرّفات مفصولة بفاصلة)
  البريد  : SMTP_HOST , SMTP_PORT , SMTP_USER , SMTP_PASS , MAIL_FROM , MAIL_TO (عدة عناوين بفاصلة)
"""
import json
import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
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
DATA_PATH = ROOT / "data" / "risk_data.json"
STATE_PATH = ROOT / "data" / "alert_state.json"
EVENTS_PATH = ROOT / "data" / "events.json"

RANK = {"green": 0, "yellow": 1, "orange": 2, "red": 3}
LABEL = {"green": "رصد روتيني", "yellow": "تنبيه مبكر", "orange": "تأهب مرتفع", "red": "طوارئ قصوى"}
NOW = datetime.now(timezone.utc)


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def parse_dt(raw):
    try:
        dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def compose(sector, old_level, data, site_url):
    w = sector.get("weather")
    lines = [
        f"⚠️ رفع مستوى الإنذار — {sector['name']}",
        f"من: {LABEL.get(old_level, old_level)}  ←  إلى: {LABEL[sector['level']]}",
        f"المرض: {sector['threat']}",
        f"مؤشر التهديد: {sector['score']}%",
        f"المنافذ: {sector['ports']}",
        "البلديات: " + "، ".join(sector["municipalities"]),
    ]
    if w:
        lines.append(f"الطقس: {w['temp_c']}°C، رطوبة {w['humidity']}%")
    conf = sector.get("confidence")
    lines.append("جودة البيانات: " + {"high": "مرتفعة (إدخال يدوي حديث)", "medium": "متوسطة (مصدر منشور)", "baseline": "خط أساس بنيوي فقط", "none": "لا توجد بيانات وبائية حديثة"}.get(conf, "غير محددة"))
    lines.append(f"المؤشر العام: {data['national_score']}%")
    lines.append("")
    lines.append("هذا تقدير نموذجي آلي وأداة دعم قرار، وليس بلاغاً ميدانياً مؤكداً ولا بديلاً عن الإبلاغ الرسمي.")
    if site_url:
        lines.append(site_url)
    return "\n".join(lines)


def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chats = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
    if not token or not chats:
        return None  # غير مُعدّ
    ok = True
    for chat in chats:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": text, "disable_web_page_preview": True},
            timeout=25,
        )
        if r.status_code != 200:
            print(f"تحذير: تيليغرام رفض الرسالة ({chat}): {r.status_code} {r.text[:150]}", file=sys.stderr)
            ok = False
    return ok


def send_email(subject, text):
    host = os.environ.get("SMTP_HOST")
    to = [a.strip() for a in os.environ.get("MAIL_TO", "").split(",") if a.strip()]
    if not host or not to:
        return None  # غير مُعدّ
    port = int(os.environ.get("SMTP_PORT", "465"))
    user = os.environ.get("SMTP_USER")
    pwd = os.environ.get("SMTP_PASS")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = os.environ.get("MAIL_FROM") or user
    msg["To"] = ", ".join(to)
    msg.set_content(text)
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=30) as s:
                if user:
                    s.login(user, pwd or "")
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as s:
                s.starttls()
                if user:
                    s.login(user, pwd or "")
                s.send_message(msg)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"تحذير: فشل إرسال البريد: {type(e).__name__}: {e}", file=sys.stderr)
        return False


def compose_event(e, site_url):
    kind = "رسمي" if e.get("official") else f"مؤكد بـ {e.get('sources_count', 2)} مصادر"
    lines = [
        f"📰 حدث تفشٍّ جديد موثَّق — {e['disease']} — {e['country']}",
        e["title"],
        f"المصدر: {e.get('source', '')} ({kind})",
    ]
    if e.get("url"):
        lines.append(e["url"])
    lines += ["", "هذا خبر مرصود آلياً وليس تأكيداً ميدانياً؛ يُراجَع من الفريق المختص قبل أي إجراء."]
    if site_url:
        lines.append(site_url)
    return "\n".join(lines)


def process_events(state, acfg, mode):
    """تنبيه بالأحداث الموثَّقة الجديدة (أمراض الإبلاغ الفوري، أو أي حدث داخل ليبيا)."""
    ev = (load_json(EVENTS_PATH, {}) or {}).get("events", [])
    cand = [e for e in ev if e.get("verified") and (e.get("tier") == "immediate" or e.get("role") == "domestic")]
    seen = state.get("seen_events")
    if seen is None:  # أول تشغيل: نسجّل الموجود بصمت
        state["seen_events"] = [e["id"] for e in cand]
        return
    seen_set = set(seen)
    fresh = []
    for e in cand:
        if e["id"] in seen_set:
            continue
        d = parse_dt(e.get("date"))
        if d and (NOW - d) <= timedelta(days=7):
            fresh.append(e)
        else:
            seen.append(e["id"])  # قديم: لا نُنبّه به
    for e in fresh[:5]:
        text = compose_event(e, acfg.get("site_url", ""))
        subject = f"[رصد] حدث تفشٍّ — {e['disease']} — {e['country']}"
        if mode == "dry_run":
            print("--- DRY RUN (حدث) ---\n" + text + "\n---------------")
            seen.append(e["id"])
            continue
        tg = send_telegram(text)
        em = send_email(subject, text)
        configured = [r for r in (tg, em) if r is not None]
        if configured and any(configured):
            seen.append(e["id"])
            print(f"أُرسل تنبيه حدث: {e['country_id']} {e['disease_code']}")
        elif not configured:
            print("حدث جديد لكن لم تُضبط قنوات الإرسال (الأسرار).")
    state["seen_events"] = seen[-500:]


def run():
    cfg = load_json(CONFIG_PATH, {})
    acfg = cfg.get("alerts", {})
    data = load_json(DATA_PATH)
    if not data:
        print("لا يوجد ملف بيانات — لا تنبيهات.")
        return 0

    upd = parse_dt(data.get("updated_at"))
    max_age = acfg.get("max_data_age_hours", 3)
    if not upd or (NOW - upd) > timedelta(hours=max_age):
        print("البيانات قديمة أو بلا تاريخ — لا تنبيهات.")
        return 0

    min_rank = RANK[acfg.get("min_level", "yellow")]
    cooldown = timedelta(hours=acfg.get("cooldown_hours", 24))
    mode = acfg.get("mode", "auto")

    state = load_json(STATE_PATH, None)
    first_run = state is None
    state = state or {"levels": {}, "last_alert": {}, "last_alert_level": {}}
    state.setdefault("last_alert_level", {})

    for sec in data["sectors"]:
        sid = sec["id"]
        new_level = sec["level"]
        old_level = state["levels"].get(sid, "green")
        last = parse_dt(state["last_alert"].get(sid)) if state["last_alert"].get(sid) else None
        escalated = RANK[new_level] > RANK[old_level]
        last_lvl = state.get("last_alert_level", {}).get(sid, "green")
        # التصعيد إلى مستوى أعلى مما أُبلغ عنه سابقاً يتجاوز فترة التهدئة دائماً
        beyond_last = RANK[new_level] > RANK[last_lvl]
        due = escalated and RANK[new_level] >= min_rank and (last is None or beyond_last or (NOW - last) >= cooldown)

        if first_run:
            state["levels"][sid] = new_level
            continue

        if due:
            text = compose(sec, old_level, data, acfg.get("site_url", ""))
            subject = f"[رصد] {LABEL[new_level]} — {sec['name']}"
            if mode == "dry_run":
                print("--- DRY RUN ---\n" + text + "\n---------------")
                state["levels"][sid] = new_level
                state["last_alert"][sid] = NOW.isoformat()
                state["last_alert_level"][sid] = new_level
                continue
            tg = send_telegram(text)
            em = send_email(subject, text)
            configured = [r for r in (tg, em) if r is not None]
            if not configured:
                print(f"تنبيه مطلوب لـ {sid} لكن لم تُضبط قنوات الإرسال (الأسرار) — لا إرسال.")
                continue  # لا نحدّث الحالة؛ يُعاد المحاولة بعد ضبط القنوات
            if any(configured):
                state["levels"][sid] = new_level
                state["last_alert"][sid] = NOW.isoformat()
                state["last_alert_level"][sid] = new_level
                print(f"أُرسل تنبيه: {sid} → {new_level}")
            else:
                print(f"فشل الإرسال لكل القنوات ({sid}) — ستُعاد المحاولة في التشغيل القادم.", file=sys.stderr)
        else:
            # انخفاض المستوى أو بقاؤه: نحدّث الحالة ليُحتسب أي ارتفاع لاحق
            if RANK[new_level] <= RANK[old_level]:
                state["levels"][sid] = new_level

    process_events(state, acfg, mode)
    state["updated_at"] = NOW.isoformat()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
        f.write("\n")
    if first_run:
        print("أول تشغيل: تمت تهيئة حالة التنبيهات بدون إرسال.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
