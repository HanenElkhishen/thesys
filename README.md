# The System

نظام داخلي لجمع الفرص من مصادر متعددة وتصديرها Excel جاهز للرفع على موقع الشركة الأساسي.

**سير العمل:** شاشة واحدة بسيطة — اختيار القسم ← مصدر مجمّع جاهز (أو رابط/رفع) ← ابدأ الفحص ← نتيجة واحدة ← Download Excel. الصفحات المتقدمة (Dashboard وAI KPI والمصادر) روابط صغيرة فوق، مش الواجهة الافتراضية.

**المصادر الافتراضية مجمّعات واسعة** زي Hot Information (جهات كتير في مكان واحد)، مش مواقع جهة واحدة: مناقصات Hot Information وTendersMap وeProcure Egypt وFreeTender Egypt، منح Opportunity Desk وOpportunities for Youth وGlobal South Opportunities وnaturefunding، فعاليات EgyptInnovate. البرامج والمسابقات لسه مفيهاش مجمّع مثبت نظيف بالفحص الحي، فالشاشة بتوجّهك لرابط أو رفع بدل ما تعرض مصدر غير مثبت. مواقع الجهة الواحدة تفضل في السجل احتياط/تحقق في الخلفية.

## الأقسام والاسكيمات

| القسم | أعمدة Excel |
| --- | ---: |
| مناقصات وممارسات | 27 |
| منح وتمويل | 33 |
| فعاليات | 32 |
| برامج وحاضنات ومسرّعات | 34 |
| مسابقات | 38 |

الاسكيمات مقفولة: لا تغيير في أسماء الأعمدة أو ترتيبها، ولا خلط بين الأقسام.

## طرق الإدخال

- **Website URL:** رابط موقع أو قسم، والنظام يكتشف إعلانات القسم المختار فقط.
- **Single URL:** رابط إعلان واحد لاستخراج بياناته فقط.
- **Upload File:** رفع ملف أو ملفات (صور، PDF، Excel، CSV، Word).

## التشغيل السريع (PostgreSQL على جهازك)

المتطلبات: Python 3.10+ وPostgreSQL شغال محليًا.

```bash
pip install -r requirements.txt
```

1. أنشئ قاعدة البيانات من `psql`:

```sql
CREATE USER thesys_user WITH PASSWORD 'كلمة-سر-قوية';
CREATE DATABASE thesys OWNER thesys_user;
```

2. انسخ `.env.example` باسم `.env` وحط كلمة السر عندك بس (لا ترفع `.env` على Git):

```
DATABASE_URL=postgresql://thesys_user:كلمة-السر@localhost:5432/thesys
THE_SYSTEM_SECRET_KEY=نص-عشوائي-طويل
```

3. افحص الاتصال وهيّئ الجداول، ثم شغّل:

```bash
python scripts/db_check.py --init
python run_local.py
```

4. افتح `http://127.0.0.1:3000/dashboard` وأنشئ حساب أول مدير من صفحة تسجيل الدخول `/login`.

عندك بيانات قديمة في `opportunities.db`؟ انقلها بـ:

```bash
python scripts/migrate_sqlite_to_postgres.py --sqlite opportunities.db --init
```

## قواعد مهمة

- **لا مراجعة يدوية:** السجل النظيف يُعتمد ويُصدَّر تلقائيًا، وغير المؤكد يُحجز تلقائيًا في Review ولا يدخل ملف الاستيراد.
- **تصدير تراكمي:** الموقع الأساسي يضيف الجديد فقط ويرفض المكرر، فكل سجل يُصدَّر مرة واحدة ويُسجَّل في Export Ledger.
- **مفتاح التكرار:** العنوان + الجهة. التعديلات بعد التصدير تظهر تنبيهات تعديل يدوي، ولا تُصدَّر كمكررات.
- **المفاتيح:** API Keys تُدخل من الواجهة أو `.env` فقط، ولا تُكتب في الكود أو النتائج أو Git.
- **استهلاك AI:** لوحة `/usage` تعرض الطلبات والتوكنز والتكلفة والكاش والميزانيات. المحتوى الثابت لا يُعاد إرساله إلى AI.

## النسخ الاحتياطي

```bash
python scripts/backup.py --database-url "$DATABASE_URL" --out backups/
python scripts/restore.py --database-url "$DATABASE_URL" --in backups/<ملف-النسخة>
```

جرّب الاستعادة على قاعدة تجريبية أولًا.

## مشاكل شائعة

- **PostgreSQL مش شغال:** تأكد أن الخدمة شغالة والمنفذ 5432.
- **كلمة السر غلط:** راجع `DATABASE_URL` في `.env`.
- **قاعدة البيانات مش موجودة:** نفّذ خطوة إنشاء `thesys` فوق.
- **موقع لا يُستخرج:** بعض المواقع محجوبة أو تحتاج دخولًا؛ النظام يوضح ذلك بدل نجاح وهمي.

## تفاصيل إضافية

- [المصادر والاسكيمات ومنهجية التقييم والاختيار](docs/SOURCES.md)
- [تفاصيل فحص Hot Information](docs/HOT_INFORMATION.md)
- [التشغيل والجودة وتكلفة AI والأمان](docs/OPERATIONS.md)
- [تقرير جودة البيانات](docs/QUALITY_REPORT.md)
- [تحليل الفجوات التقنية](docs/TECHNICAL_GAP_ANALYSIS.md)

## الاختبارات

```bash
python -m pytest tests/ -q
```
