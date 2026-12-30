منظومة رصد | RASAD 

تصميم وتطوير: محمد جلال النفاتي

منظومة إنذار مبكر للأوبئة العابرة للحدود — موقع ثابت على GitHub Pages يُحدَّث آلياً.

هيكل المستودع

index.html                      الصفحة (تقرأ data/*.json)
requirements.txt                مكتبات بايثون
ews/pipeline.py                 محرك حساب المؤشرات (48 مرضاً لكل قطاع)
ews/events.py                   جمع أخبار التفشي وتصنيفها والتحقق منها
ews/registry.json               سجل الأمراض الـ 48 (كلمات البحث والشدة والمناخ)
ews/alerts.py                   تنبيهات تيليغرام/بريد
ews/report.py                   تقرير PDF أسبوعي
ews/config.json                 القطاعات والأوزان والعتبات والتنبيهات
data/risk_data.json             ناتج المحرك (يُولَّد آلياً)
data/events.json                أحدث الأحداث المرصودة (يُولَّد آلياً)
data/epi_manual.json            إدخال يدوي اختياري لأرقام الحالات
data/history.json               سجل يومي (يُولَّد آلياً)
.github/workflows/sync-data.yml     تحديث كل ساعة
.github/workflows/weekly-report.yml تقرير PDF كل أحد

الإعداد (مرة واحدة)

1. Settings ← Pages ← Source: Deploy from a branch ← الفرع main والمجلد / (root).
2. Settings ← Actions ← General ← Workflow permissions ← Read and write permissions.
3. غيّر site_url في ews/config.json إلى رابط موقعك.
4. (اختياري) أسرار التنبيهات: Settings ← Secrets and variables ← Actions:
TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, MAIL_FROM, MAIL_TO
5. Actions ← Sync Outbreak & Risk Data ← Run workflow.

ملاحظات

• المؤشرات تقديرية وأداة دعم قرار، وليست بلاغات ميدانية مؤكدة.
• يُحدَّث كل ساعة: الطقس، إشعارات WHO DON، أخبار التفشي (Google News)، وأرقام كوليرا ECDC عند صدورها.
• لا يُحتسب حدث إلا إذا كان من مصدر رسمي أو مؤكداً من مصدرين مستقلين؛ غير المؤكد يُعرض ولا يدخل في المؤشر.
• أرقام الحالات الفعلية لغير الكوليرا تُدخل يدوياً في data/epi_manual.json (لا مصدر مجاني لحظي).
• خط الأساس البنيوي (ews/baseline.json): أمراض متوطنة معروفة تعطي كل قطاع قيمة منخفضة خضراء دائماً، ويحل محلها الدليل الفعلي تلقائياً.
• (اختياري) مصدر ReliefWeb الرسمي: سجّل اسم تطبيق مجاني ثم أضفه كسر RELIEFWEB_APPNAME.
• لإضافة خلاصات RSS رسمية (مثل Africa CDC) ضعها في ews/config.json ← news.extra_feeds: {"name": "...", "url": "...", "official": true}.
