index.html                      الصفحة (تقرأ data/*.json)
requirements.txt                مكتبات بايثون
ews/pipeline.py                 محرك حساب المؤشرات
ews/alerts.py                   تنبيهات تيليغرام/بريد
ews/report.py                   تقرير PDF أسبوعي
ews/config.json                 القطاعات والأوزان والعتبات والتنبيهات
data/risk_data.json             ناتج المحرك (يُولَّد آلياً)
data/epi_manual.json            إدخال يدوي اختياري لأرقام الحالات
data/history.json               سجل يومي (يُولَّد آلياً)
.github/workflows/sync-data.yml     تحديث كل ساعة
.github/workflows/weekly-report.yml تقرير PDF كل أحد
