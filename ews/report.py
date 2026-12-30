#!/usr/bin/env python3
"""التقرير الأسبوعي PDF لمنظومة رصد.

التشغيل:  python -m ews.report
المدخلات: data/risk_data.json , data/history.json
المخرجات: reports/rasad-weekly-YYYY-MM-DD.pdf  و  reports/latest.pdf
المتطلبات: Chrome/Chromium (الأفضل) أو wkhtmltopdf، مع خط عربي (Noto أو DejaVu) على النظام.
"""
import html
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

def find_root():
    """يحدد جذر المستودع حتى لو وُضع الملف في غير مكانه المعتاد."""
    here = Path(__file__).resolve().parent
    for c in (Path.cwd(), here.parent, here):
        if (c / "ews" / "config.json").exists() or (c / "config.json").exists() or (c / "data").is_dir():
            return c
    return Path.cwd()


ROOT = find_root()
DATA_PATH = ROOT / "data" / "risk_data.json"
HISTORY_PATH = ROOT / "data" / "history.json"
EVENTS_PATH = ROOT / "data" / "events.json"
OUT_DIR = ROOT / "reports"
KEEP = 12  # عدد التقارير المحفوظة

NOW = datetime.now(timezone.utc)
LABEL = {"green": "رصد روتيني", "yellow": "تنبيه مبكر", "orange": "تأهب مرتفع", "red": "طوارئ قصوى"}
COLOR = {"green": "#16a34a", "yellow": "#ca8a04", "orange": "#ea580c", "red": "#dc2626"}
CONF = {"high": "مرتفعة", "medium": "متوسطة", "baseline": "خط أساس بنيوي", "none": "لا توجد بيانات حديثة"}


def esc(x):
    return html.escape(str(x))


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def iso_week(d):
    return d.isocalendar()[1]


def build_html(data, hist, events=None):
    upd = None
    try:
        upd = datetime.fromisoformat(str(data.get("updated_at")).replace("Z", "+00:00"))
    except ValueError:
        pass
    sectors = data["sectors"]
    top = sectors[0]
    counts = {k: sum(1 for s in sectors if s["level"] == k) for k in LABEL}
    ref = "RASAD-W{:02d}-{}".format(iso_week(NOW), NOW.strftime("%Y%m%d"))

    rows = ""
    for s in sectors:
        w = s.get("weather")
        wtxt = f"{w['temp_c']}°C / {w['humidity']}%" if w else "—"
        rows += (
            "<tr><td>{n}</td><td>{p}</td><td>{t}</td><td><b>{sc}%</b></td>"
            "<td style='color:{c};font-weight:bold'>{lv}</td><td>{cf}</td><td>{w}</td></tr>"
        ).format(
            n=esc(s["name"]), p=esc(s["ports"]), t=esc(s["threat"]), sc=s["score"],
            c=COLOR[s["level"]], lv=LABEL[s["level"]], cf=CONF.get(s.get("confidence"), "—"), w=esc(wtxt),
        )

    days = (hist or {}).get("daily", [])[-7:]
    if len(days) >= 2:
        trend = "<table><tr><th>التاريخ</th><th>المؤشر العام</th><th>أعلى قطاع</th><th>القطاع</th></tr>"
        for d in days:
            trend += "<tr><td>{}</td><td>{}%</td><td>{}%</td><td>{}</td></tr>".format(
                esc(d["date"]), d["national"], d["max"], esc(d.get("max_id", "")))
        trend += "</table>"
    else:
        trend = "<p>لا يتوفر بعد سجل كافٍ (يتراكم يومياً).</p>"

    ev_rows = ""
    for e in (events or [])[:12]:
        if not e.get("verified"):
            continue
        kind = "رسمي" if e.get("official") else "مؤكد بمصدرين"
        ev_rows += "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            esc(str(e.get("date", ""))[:10]), esc(e.get("country", "")), esc(e.get("disease", "")),
            esc((e.get("title", ""))[:90]), esc(kind + " - " + e.get("source", "")))
    ev_html = ("<table><tr><th>التاريخ</th><th>الدولة</th><th>المرض</th><th>العنوان</th><th>المصدر</th></tr>" + ev_rows + "</table>") \
        if ev_rows else "<p>لا توجد أحداث موثَّقة حديثة.</p>"

    srcs = ""
    for s in data.get("sources", []):
        ok = s.get("status") == "ok"
        srcs += "<tr><td>{}</td><td style='color:{}'>{}</td><td>{}</td></tr>".format(
            esc(s.get("name", "")), "#16a34a" if ok else "#dc2626", "متصل" if ok else "غير متاح", esc(s.get("note", "")))

    meth = "".join(f"<li>{esc(m)}</li>" for m in data.get("methodology", []))
    no_data = [s["name"] for s in sectors if s.get("confidence") == "none"]
    nd_html = ""
    if no_data:
        nd_html = "<p class='warn'>قطاعات بلا بيانات وبائية حديثة (المؤشر لا يعني غياب الخطر): " + "، ".join(esc(n) for n in no_data) + ".</p>"

    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>تقرير رصد الأسبوعي</title>
<style>
body {{ font-family: 'Noto Naskh Arabic','Noto Sans Arabic','DejaVu Sans',Arial,sans-serif; direction: rtl; text-align: right; color:#0f172a; font-size: 13px; line-height: 1.7; }}
h1 {{ font-size: 21px; margin: 0 0 2px 0; }}
h2 {{ font-size: 15px; border-bottom: 1px solid #94a3b8; padding-bottom: 3px; margin-top: 18px; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 6px; table-layout: fixed; }}
th, td {{ border: 1px solid #cbd5e1; padding: 5px 7px; text-align: right; font-size: 11.5px; word-wrap: break-word; overflow: hidden; }}
th {{ background: #f1f5f9; }}
.head {{ border-bottom: 3px solid #0f172a; padding-bottom: 8px; margin-bottom: 10px; }}
.meta {{ color:#475569; font-size: 12px; }}
.warn {{ color:#b45309; font-weight: bold; }}
.note {{ color:#475569; font-size: 11.5px; }}
.sig td {{ border: none; padding-top: 34px; font-weight: bold; }}
</style></head><body>
<div class="head">
  <h1>منظومة رصد | <span dir="ltr">RASAD</span> - تقرير الموقف الأسبوعي</h1>
  <div class="meta">الإنذار المبكر والتنبؤ بالأوبئة العابرة للحدود &nbsp;|&nbsp; المرجع: {esc(ref)} &nbsp;|&nbsp; تاريخ الإصدار: {NOW.strftime('%Y-%m-%d')} (الأسبوع {iso_week(NOW)})</div>
  <div class="meta">تاريخ آخر تحديث للبيانات: {esc(upd.strftime('%Y-%m-%d %H:%M UTC')) if upd else 'غير محدد'}</div>
</div>

<h2>أولاً: ملخص الموقف</h2>
<p>المؤشر العام <b>{data['national_score']}%</b> (المتوسط الحسابي للقطاعات الست). أعلى قطاع: <b>{esc(top['name'])}</b> بمؤشر <b>{top['score']}%</b>
(<span style="color:{COLOR[top['level']]};font-weight:bold">{LABEL[top['level']]}</span>) — التهديد: {esc(top['threat'])}.</p>
<p>توزيع القطاعات: طوارئ قصوى {counts['red']} | تأهب مرتفع {counts['orange']} | تنبيه مبكر {counts['yellow']} | رصد روتيني {counts['green']}.</p>
{nd_html}

<h2>ثانياً: تقييم قطاعات الحدود والمنافذ</h2>
<table>
<tr><th>القطاع</th><th>المنفذ</th><th>التهديد الحاكم</th><th>المؤشر</th><th>المستوى</th><th>جودة البيانات</th><th>الطقس</th></tr>
{rows}
</table>

<h2>ثالثاً: اتجاه المؤشر (آخر 7 أيام مسجلة)</h2>
{trend}

<h2>رابعاً: أحدث الأحداث الموثَّقة (رسمية أو مؤكدة بمصدرين)</h2>
{ev_html}

<h2>خامساً: حالة مصادر البيانات</h2>
<table><tr><th>المصدر</th><th>الحالة</th><th>ملاحظة</th></tr>{srcs}</table>

<h2>سادساً: المنهجية</h2>
<ul>{meth}</ul>

<p class="note">تنويه: مؤشرات هذا التقرير ناتجة عن نمذجة تقديرية آلية وبيانات منشورة من مصادر خارجية، وليست بلاغات ميدانية مؤكدة.
المنظومة أداة دعم قرار ولا تُغني عن الإبلاغ الرسمي عبر القنوات المعتمدة ولا عن التقييم الوبائي الميداني.</p>

<table class="sig"><tr>
<td>إعداد: وحدة الرصد والتحليل (آلي)<br><span style="font-weight:normal;font-size:11px">تصميم وتطوير المنظومة: محمد جلال النفاتي</span></td>
<td>اعتماد: المشرف العام على المنظومة<br><span style="font-weight:normal;font-size:11px">التوقيع والختم: ______________</span></td>
</tr></table>
</body></html>"""


def make_pdf(html_path, pdf_path):
    """يحاول Chrome/Chromium أولاً (أدق في العربية)، ثم wkhtmltopdf احتياطاً."""
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        exe = shutil.which(name)
        if not exe:
            continue
        cmd = [exe, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-pdf-header-footer",
               f"--print-to-pdf={pdf_path}", html_path.resolve().as_uri()]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            print(f"تحذير: انتهت مهلة {name}", file=sys.stderr)
            continue
        if pdf_path.exists() and pdf_path.stat().st_size > 5000:
            print(f"المحرك: {name}")
            return True
        print(f"تحذير: فشل {name}: {res.stderr[:200]}", file=sys.stderr)
    exe = shutil.which("wkhtmltopdf")
    if exe:
        cmd = [exe, "--quiet", "--enable-local-file-access", "--encoding", "utf-8", "-s", "A4",
               "-T", "14mm", "-B", "14mm", "-L", "14mm", "-R", "14mm", str(html_path), str(pdf_path)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if pdf_path.exists() and pdf_path.stat().st_size > 5000:
            print("المحرك: wkhtmltopdf (احتياطي)")
            return True
        print("تحذير: فشل wkhtmltopdf: " + res.stderr[:200], file=sys.stderr)
    return False


def main():
    data = load_json(DATA_PATH)
    if not data or not data.get("sectors"):
        print("::error::data/risk_data.json غير موجود أو فارغ", file=sys.stderr)
        return 1
    hist = load_json(HISTORY_PATH, {})
    events = (load_json(EVENTS_PATH, {}) or {}).get("events", [])
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    stem = "rasad-weekly-" + NOW.strftime("%Y-%m-%d")
    html_path = OUT_DIR / (stem + ".html")
    pdf_path = OUT_DIR / (stem + ".pdf")
    html_path.write_text(build_html(data, hist, events), encoding="utf-8")

    if not make_pdf(html_path, pdf_path):
        print("::error::فشل توليد PDF (لا Chrome ولا wkhtmltopdf يعملان) — حُفظ التقرير بصيغة HTML: " + str(html_path), file=sys.stderr)
        return 1
    html_path.unlink(missing_ok=True)
    shutil.copyfile(pdf_path, OUT_DIR / "latest.pdf")

    # الاحتفاظ بآخر KEEP تقارير فقط
    olds = sorted(OUT_DIR.glob("rasad-weekly-*.pdf"))
    for f in olds[:-KEEP]:
        f.unlink(missing_ok=True)
    print(f"تم: {pdf_path.name}  ({pdf_path.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
