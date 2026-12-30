"""طبقة الأحداث — تجمع أخبار التفشي كل ساعة وتصنّفها وتتحقق منها.

المصادر:
  - إشعارات WHO DON (تُمرَّر من المحرك).
  - Google News RSS: استعلام لكل دولة (بدون مفتاح).
  - خلاصات RSS/Atom إضافية من config.json → news.extra_feeds (اختياري).

قاعدة التوثيق (قرارك السابق): لا يُحتسب حدث إلا إذا كان
  (أ) من مصدر رسمي (نطاق في official_domains)، أو
  (ب) مؤكداً من مصدرين مستقلين (ناشران مختلفان) لنفس الدولة والمرض.
الأحداث غير المؤكدة تُعرض بوسم "غير مؤكد" ولا تدخل في حساب المؤشر.
"""
import hashlib
import os
import html as htmllib
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus, urlparse

import requests

HEADERS = {"User-Agent": "RASAD-EWS/1.0"}
TIMEOUT = 25
OUTBREAK_TERMS = re.compile(
    r"outbreak|epidemic|cases|deaths?|surge|cluster|alert|confirmed|spread|infections?|infected|"
    r"emergency|warns?|rising|suspected|contagious",
    re.I,
)


BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36")


def _get_text(url, attempts=2, backoff=3, browser=False):
    last = None
    headers = dict(HEADERS)
    if browser:
        headers.update({"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9",
                        "Accept": "application/rss+xml, application/xml, text/xml, application/json, */*"})
    for i in range(attempts):
        try:
            r = requests.get(url, headers=headers, timeout=TIMEOUT)
            r.raise_for_status()
            return r.text
        except Exception as e:  # noqa: BLE001
            last = e
            if i < attempts - 1:
                time.sleep(backoff * (i + 1))
    raise last


def strip_tags(s):
    s = re.sub(r"<[^>]+>", " ", s or "")
    s = htmllib.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def domain_of(url):
    try:
        d = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return d[4:] if d.startswith("www.") else d


def is_official(domain, official_domains):
    return any(domain == d or domain.endswith("." + d) for d in official_domains)


def _parse_date(s):
    if not s:
        return None
    s = s.strip()
    try:
        dt = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def parse_feed(xml_text):
    """يقرأ RSS 2.0 أو Atom ويرجع قائمة عناصر موحّدة."""
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue

        def txt(name):
            for ch in it:
                if ch.tag.split("}")[-1] == name:
                    return (ch.text or "").strip()
            return ""

        link = txt("link")
        if not link:  # Atom: <link href="..."/>
            for ch in it:
                if ch.tag.split("}")[-1] == "link" and ch.attrib.get("href"):
                    link = ch.attrib["href"]
                    break
        src_name, src_url = "", ""
        for ch in it:
            if ch.tag.split("}")[-1].lower() == "source":
                src_name = (ch.text or "").strip()
                src_url = ch.attrib.get("url", "")
        items.append({
            "title": strip_tags(txt("title")),
            "link": link,
            "date": _parse_date(txt("pubDate") or txt("updated") or txt("published")),
            "summary": strip_tags(txt("description") or txt("summary")),
            "source_name": src_name,
            "source_url": src_url,
        })
    return items


def build_matchers(registry, countries):
    dis = []
    for code, d in registry.items():
        kws = d.get("keywords") or []
        if kws:
            rx = re.compile(r"\b(?:" + "|".join(re.escape(k) for k in kws) + r")\b", re.I)
            dis.append((code, rx))
    ctr = [(c["id"], re.compile(c["regex"])) for c in countries]
    return dis, ctr


def classify(text, dis_matchers, ctr_matchers):
    codes = [code for code, rx in dis_matchers if rx.search(text)]
    # الكزاز: الوليدي مقابل غير الوليدي
    if "WKL-18" in codes and re.search(r"neonatal", text, re.I):
        codes = [c for c in codes if c != "WKL-18"] + (["IMM-15"] if "IMM-15" not in codes else [])
    if "IMM-15" in codes and "WKL-18" in codes:
        codes.remove("WKL-18")
    # السل المقاوم يغطي السل العادي
    if "WKL-16" in codes and "WKL-19" in codes:
        codes.remove("WKL-19")
    # الأنفلونزا ضمن إنفلونزا الطيور
    ctrs = [cid for cid, rx in ctr_matchers if rx.search(text)]
    return codes[:3], ctrs[:3]


def fetch_reliefweb(country_en, appname):
    """ReliefWeb API (اختياري): يحتاج اسم تطبيق مسجّلاً مجاناً، ويُفعَّل بالسر RELIEFWEB_APPNAME."""
    params = [("appname", appname), ("limit", "40"), ("sort[]", "date.created:desc"),
              ("filter[field]", "country.name"), ("filter[value]", country_en),
              ("query[value]", "cholera OR measles OR meningitis OR malaria OR diphtheria OR plague OR hemorrhagic OR outbreak OR epidemic"),
              ("fields[include][]", "title"), ("fields[include][]", "url"),
              ("fields[include][]", "date.created"), ("fields[include][]", "source.name")]
    last = None
    for i in range(2):
        try:
            r = requests.get("https://api.reliefweb.int/v2/reports", params=params, headers=HEADERS, timeout=TIMEOUT)
            r.raise_for_status()
            items = []
            for d in r.json().get("data", []):
                f = d.get("fields", {})
                dt = _parse_date((f.get("date") or {}).get("created", ""))
                src = (f.get("source") or [{}])[0].get("name", "ReliefWeb")
                items.append({"title": strip_tags(f.get("title", "")), "link": f.get("url", ""), "date": dt,
                              "summary": "", "source_name": src, "source_url": "https://reliefweb.int"})
            return items
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3)
    raise last


QUERY_TERMS = ('outbreak OR epidemic OR cholera OR measles OR meningitis OR malaria OR '
               '"hemorrhagic fever" OR diphtheria OR plague')


def fetch_gdelt(names):
    """GDELT DOC API: مجاني وبدون مفتاح. نجمع عدة دول في طلب واحد لتفادي خطأ 429."""
    import json as _json
    q = "(" + " OR ".join(names) + f") ({QUERY_TERMS}) sourcelang:english"
    url = ("https://api.gdeltproject.org/api/v2/doc/doc?query=" + quote_plus(q) +
           "&mode=artlist&format=json&maxrecords=250&timespan=14d&sort=datedesc")
    txt = _get_text(url, attempts=3, backoff=12)
    data = _json.loads(txt)
    items = []
    for a in data.get("articles", []):
        try:
            dt = datetime.strptime(a["seendate"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except (KeyError, ValueError):
            continue
        dom = (a.get("domain") or domain_of(a.get("url", ""))).lower()
        dom = dom[4:] if dom.startswith("www.") else dom
        items.append({"title": strip_tags(a.get("title", "")), "link": a.get("url", ""), "date": dt, "summary": "",
                      "source_name": dom, "source_url": "https://" + dom if dom else ""})
    return items


def fetch_google(names):
    country_en = names[0]
    q = f'{country_en} ({QUERY_TERMS} OR "disease") when:14d'
    url = "https://news.google.com/rss/search?q=" + quote_plus(q) + "&hl=en&gl=US&ceid=US:en"
    return parse_feed(_get_text(url, attempts=2, backoff=3, browser=True))


def fetch_bing(names):
    from urllib.parse import parse_qs
    country_en = names[0]
    q = f'{country_en} ({QUERY_TERMS})'
    url = "https://www.bing.com/news/search?q=" + quote_plus(q) + "&format=rss&setlang=en"
    items = parse_feed(_get_text(url, attempts=2, backoff=3, browser=True))
    for it in items:  # رابط Bing وسيط: نستخرج الرابط الحقيقي للناشر
        if "bing.com/news/apiclick" in (it.get("link") or ""):
            real = parse_qs(urlparse(it["link"]).query).get("url", [""])[0]
            if real:
                it["link"] = real
        if not it.get("source_url"):
            it["source_url"] = "https://" + domain_of(it.get("link", "")) if it.get("link") else ""
    return items


# (الاسم، الدالة، الفاصل بالثواني بين الطلبات، حجم المجموعة من الدول في الطلب الواحد)
PROVIDERS = {
    "gdelt": ("أخبار (GDELT)", fetch_gdelt, 10, 3),
    "google": ("أخبار (Google News)", fetch_google, 1.5, 1),
    "bing": ("أخبار (Bing News)", fetch_bing, 1.5, 1),
}


def google_news_url(country_en):
    q = f'{country_en} (outbreak OR epidemic OR cholera OR measles OR meningitis OR malaria OR "hemorrhagic fever" OR "disease") when:14d'
    return "https://news.google.com/rss/search?q=" + quote_plus(q) + "&hl=en&gl=US&ceid=US:en"


def collect(cfg, registry, now, don_items=None):
    """يرجع (الأحداث، حالة المصادر)."""
    news_cfg = cfg.get("news", {})
    countries = cfg.get("countries", [])
    official = cfg.get("official_domains", [])
    dis_m, ctr_m = build_matchers(registry, countries)
    raw = []       # (feed_kind, item)
    status = []

    # --- WHO DON (رسمي دائماً، ويتجاوز شرط كلمات التفشي)
    if don_items is not None:
        for it in don_items:
            raw.append(("don", {
                "title": it["title"], "link": it.get("url") or "https://www.who.int/emergencies/disease-outbreak-news",
                "date": it["date"], "summary": "", "source_name": "WHO", "source_url": "https://www.who.int"}))

    # --- مزودو الأخبار (كلها تُجمع لزيادة فرص التوثيق بمصدرين)
    wanted = news_cfg.get("providers") or (["gdelt", "google", "bing"] if news_cfg.get("google_news", True) else [])
    for pname in wanted:
        if pname not in PROVIDERS:
            continue
        label, fn, gap, batch = PROVIDERS[pname]
        groups = [countries[i:i + batch] for i in range(0, len(countries), batch)]
        ok, fail, consecutive, last_err = 0, 0, 0, None
        for idx, grp in enumerate(groups):
            if consecutive >= 3:  # قاطع دائرة: لا نضيّع الوقت إن كان المصدر محجوباً
                fail += len(groups) - idx
                break
            names = [c["en"] for c in grp]
            try:
                for it in fn(names):
                    raw.append(("news", it))
                ok += 1
                consecutive = 0
            except Exception as e:  # noqa: BLE001
                fail += 1
                consecutive += 1
                last_err = f"{type(e).__name__}: {str(e)[:120]}"
                print(f"تحذير: فشل {label} ({', '.join(names)}) — {last_err}", file=sys.stderr)
            time.sleep(gap)
        status.append({"name": label, "ok": ok > 0,
                       "note": f"{ok}/{ok + fail} طلبات" + (f" — {last_err}" if last_err and not ok else "")})

    # --- ReliefWeb (اختياري)
    rw_app = os.environ.get("RELIEFWEB_APPNAME", "").strip()
    if rw_app:
        ok, fail, last_err = 0, 0, None
        for c in countries:
            try:
                for it in fetch_reliefweb(c["en"], rw_app):
                    raw.append(("official_feed", it))
                ok += 1
            except Exception as e:  # noqa: BLE001
                fail += 1
                last_err = f"{type(e).__name__}: {str(e)[:120]}"
                print(f"تحذير: فشل ReliefWeb ({c['en']}) — {last_err}", file=sys.stderr)
            time.sleep(1)
        status.append({"name": "ReliefWeb", "ok": ok > 0,
                       "note": f"{ok}/{ok + fail} دول" + (f" — {last_err}" if last_err and not ok else "")})

    # --- خلاصات إضافية
    for f in news_cfg.get("extra_feeds", []):
        try:
            items = parse_feed(_get_text(f["url"]))
            kind = "official_feed" if f.get("official") else "news"
            for it in items:
                it["source_name"] = it["source_name"] or f.get("name", "")
                raw.append((kind, it))
            status.append({"name": f.get("name", f["url"]), "ok": True, "note": f"{len(items)} عنصراً"})
        except Exception as e:  # noqa: BLE001
            status.append({"name": f.get("name", f["url"]), "ok": False, "note": f"{type(e).__name__}: {e}"})
            print(f"تحذير: فشل الخلاصة {f.get('name')} — {e}", file=sys.stderr)

    # --- تصنيف وإزالة التكرار
    events = {}
    off_max = news_cfg.get("official_max_days", 180)
    news_max = news_cfg.get("news_max_days", 45)
    for kind, it in raw:
        dt = it.get("date")
        if not dt or not it.get("title"):
            continue
        text = it["title"] + " " + it.get("summary", "")
        if kind == "news" and not OUTBREAK_TERMS.search(text):
            continue
        codes, ctrs = classify(text, dis_m, ctr_m)
        if not codes or not ctrs:
            continue
        pub_domain = domain_of(it.get("source_url")) or domain_of(it.get("link"))
        official_item = kind in ("don", "official_feed") or is_official(pub_domain, official)
        age = (now - dt).days
        if age < 0:
            age = 0
        if age > (off_max if official_item else news_max):
            continue
        for cid in ctrs:
            for code in codes:
                key = hashlib.sha1(f"{it['title'].lower()}|{pub_domain}|{cid}|{code}".encode("utf-8")).hexdigest()[:12]
                if key in events:
                    continue
                events[key] = {
                    "id": key, "date": dt, "country_id": cid, "disease_code": code,
                    "title": it["title"], "source": it.get("source_name") or pub_domain,
                    "domain": pub_domain, "url": it.get("link", ""), "official": official_item,
                }

    # --- التحقق: رسمي أو مصدران مستقلان (خلال نافذة الأخبار)
    min_src = news_cfg.get("verify_min_sources", 2)
    groups = {}
    for e in events.values():
        if (now - e["date"]).days <= news_max:
            groups.setdefault((e["country_id"], e["disease_code"]), set()).add(e["domain"])
    out = []
    for e in events.values():
        n = len(groups.get((e["country_id"], e["disease_code"]), set()) or {e["domain"]})
        e["sources_count"] = n
        e["verified"] = bool(e["official"] or n >= min_src)
        out.append(e)
    out.sort(key=lambda e: e["date"], reverse=True)
    return out, status
