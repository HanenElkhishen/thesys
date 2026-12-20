# المصادر والاسكيمات والمنهجية

> نُقل من README للحفاظ على بساطته. [رجوع](../README.md)

## دليل المصادر واسكيمات الاستيراد وتقييم النشاط

المشروع الحالي بيستخرج المناقصات والممارسات من Hot Information، وخطة التوسّع هي استخراج الفرص من دليل مصادر BDI كاملًا، مش من المناقصات بس. كل موقع مصدر له طريقة استخراج مختلفة وبيانات مختلفة عن غيره، فالتقييم والاختيار بيتموا مصدرًا مصدرًا قبل بناء أي مستخرج جديد.

### دليل المصادر

ملف الدليل `Sources_Directory_v5_Activity_Columns_2026-12-16.xlsx` فيه 400 صف مصادر لـ371 جهة (نفس الجهة ممكن تظهر في أكتر من تصنيف بنفس SourceID):

| التصنيف | عدد المصادر | شيت الدليل |
| --- | ---: | --- |
| مناقصات وممارسات | 189 | `Sources_Tenders` |
| منح وتمويل | 87 | `Sources_Grants` |
| فعاليات | 65 | `Sources_Events` |
| برامج وحاضنات ومسرّعات | 53 | `Sources_Programs` |
| مسابقات | 6 | `Sources_Competitions` |

الدليل فيه كمان `ExtractionMethods` و`Extraction_Guide` و`ID_Map`. ملحوظة: Hot Information نفسه، وهو المصدر الوحيد المثبت عمليًا في المشروع الحالي، مش موجود في الدليل.

### اسكيمات الاستيراد v1.7.0 (مقفولة)

كل تصنيف له قالب استيراد خاص بيه، و**ممنوع تغيير أي اسكيما** (لا أعمدة ولا ترتيب ولا أسماء):

| التصنيف | القالب | عدد الأعمدة | حقول مميزة |
| --- | --- | ---: | --- |
| مناقصات وممارسات | `opportunity-import-tender-v1.7.0-template.xlsx` | 27 | التأمين الابتدائي وعملته، فئة المتقدمين، قطاعات BDI |
| منح وتمويل | `opportunity-import-funding-v1.7.0-template.xlsx` | 33 | قيمة المنحة ونصيب كل مستفيد، الدول والفئات المؤهلة |
| فعاليات | `opportunity-import-event-v1.7.0-template.xlsx` | 32 | نوع الفعالية، تاريخ البدء والانتهاء، المكان، السعر، الحضور |
| برامج | `opportunity-import-program-v1.7.0-template.xlsx` | 34 | مدة البرنامج ونوعه، حجم التمويل، تكلفة المشاركة، حجم الدفعة |
| مسابقات | `opportunity-import-competition-v1.7.0-template.xlsx` | 38 | قيمة الجائزة وحالتها، عدد الفائزين، معايير التحكيم |

الاسكيمات الخمسة بتشارك نواة واحدة: العنوان والوصف بالعربي والإنجليزي، الجهة ونوعها، نوع الموعد النهائي، جهات الاتصال، روابط المصدر والمجمّع، و`Custom Fields`. كل فرصة بتتملى في اسكيما تصنيفها هي بس.

### منهجية تقييم نشاط المصادر

التقييم بيقيس نشاط كل مصدر في تصنيفه بثلاثة حقول في شيت الدليل: `Frequency` و`Last [Type] Publish Date` و`Count/Month`، بنفس النوافذ لكل التصنيفات:

- **Frequency:** عدد الإعلانات المؤهلة الفريدة المنشورة من 2025-12-17 إلى 2026-12-16، مصنّفًا: `Weekly or more` (52+)، `Monthly` (12–51)، `Quarterly` (4–11)، `Occasional` (1–3)، `None observed` (صفر بعد مراجعة سنوية كاملة)، أو `Unknown` لو النشاط السنوي مش قابل للتحديد بموثوقية.
- **Last Publish Date:** أحدث تاريخ نشر موثّق لإعلان مؤهل في أو قبل 2026-12-16. تاريخ النشر هو تاريخ الإعلان الأصلي، مش الموعد النهائي ولا تاريخ بدء الفعالية أو البرنامج.
- **Count/Month:** العدد الدقيق للإعلانات المؤهلة الفريدة المنشورة من 2026-11-16 إلى 2026-12-16 شاملًا الطرفين. ده عدد فعلي لفترة ثابتة 31 يوم، مش متوسط شهري ولا تقدير. الصفر بيتكتب بس بعد مراجعة كاملة للفترة، و`Unknown` لو العدد الدقيق مش قابل للإثبات.

تعريف الإعلان المؤهل بيختلف حسب التصنيف: مناقصة أو ممارسة جديدة (والمزايدات والتأجيلات والاستدراكات مستبعدة)، دعوة منح أو تمويل جديدة، إعلان فعالية جديد، فتح باب تقديم لدفعة برنامج جديدة، أو دورة مسابقة جديدة. الصفحات التعريفية الدائمة من غير إعلان مؤرخ، وأخبار النتائج والفائزين، والتكرارات وإعادة النشر، كلها مستبعدة من العد. المصدر غير المتاح مش مصدر نشاطه صفر.

بعض المواقع بطيئة جدًا وبتحتاج مهلات طويلة وإعادة محاولة، وبعض المواقع الرسمية بتظهر تحذير شهادة وبتتفتح من Advanced للقراءة العامة فقط على الدومين الرسمي المتحقق منه. لا يتم تجاوز تسجيل الدخول أو CAPTCHA أو الاشتراكات أو متطلبات السجل التجاري.

### اختيار أقوى المصادر

الاختيار بيتم داخل كل تصنيف على أساس: حجم وحداثة النشر الفعلي، الصلة بمصر وأهلية المتقدمين المصريين، سهولة الوصول، قابلية الاستخراج والـOCR، اكتمال حقول اسكيما التصنيف، عدم التكرار مع مصادر تانية، وتكلفة الصيانة. أكبر اسم مش بالضرورة أقوى مصدر، وبوابة واحدة نشيطة وسهلة الاستخراج ممكن تغني عن عشرات المواقع قليلة النشر.

نتائج التقييم وترتيب أقوى المصادر موثقة في قسم «نتائج تقييم واختيار المصادر» أدناه، مع تحديث أعمدة النشاط في الشيت المقيّم وتقرير أدلة مصدرًا مصدرًا.

### خطة موقع استخراج متعدد المصادر (زي المشروع الحالي)

الموقع الجديد هيبقى تعميمًا للمشروع الحالي من مصدر واحد (Hot Information) إلى مصادر الدليل المختارة في التصنيفات الخمسة، مع الحفاظ على نفس فكرة العمل: اكتشاف الإعلانات، استخراجها، هيكلتها في اسكيما تصنيفها، مراجعة ما يحتاج مراجعة، وتصدير JSON/Excel.

**إيه اللي هيُستخدم من المشروع الحالي كما هو:**
- واجهة Flask العربية ونظام مهام الفحص مع الإيقاف وإعادة فحص الأخطاء فقط.
- سلسلة مزوّدي OCR والبدائل: Gemini أساسيًا للاستخراج المنظّم من الصور، وOpenRouter وGoogle Cloud Vision كبدائل.
- منطق استبعاد المزايدات وفصل العمليات المختلطة، وملف التأجيلات والاستدراكات وإعادة الطرح المستقل للمناقصات.
- تصنيف القطاعات وفئات المتقدمين بدليل نصي، ودليل الجهات وروابطها الرسمية.
- التصدير المنظّم بنفس أعمدة الاسكيما المقفولة لكل تصنيف.

**إيه اللي هيتعمم بدل ما يتكرر لكل موقع:**
- سجل مصادر واحد (Source Registry) مولّد من دليل المصادر المصحّح: لكل مصدر تصنيفه، رابطه الصحيح لصفحة الإعلانات، نمط الاستخراج، جدول الفحص، وحالة الوصول.
- محركات استخراج حسب النمط مش حسب الموقع: WordPress/API، HTML ثابت، موقع ديناميكي/JSON API، PDF نصي، PDF ممسوح أو صور بـOCR، Excel/CSV، RSS. كل مصدر له إعدادات صغيرة (رابط القائمة، التصفح، شكل صفحة التفاصيل والمرفقات)، والكود المخصص للمصادر الشاذة بس.
- الـOCR بـGemini للصور والممسوحات فقط؛ البيانات HTML/API/PDF النصية تتقرأ مباشرة أرخص وأدق، وGemini يتدخل في الهيكلة والتصنيف عند الحاجة.
- قاعدة بيانات لحالة الفحص: آخر إعلان شوهد لكل مصدر، بصمات الإعلانات لمنع التكرار عبر المصادر والمجمّعات، وربط التأجيلات والاستدراكات بأصلها، وطابور مراجعة يدوية للحالات غير المؤكدة.
- جدولة فحص حسب نشاط كل مصدر المقاس في التقييم، ومراقبة صحة المصادر (روابط ميتة، تغيّر شكل الصفحة، بطء، تحذيرات شهادة على الدومينات الرسمية).

**ترتيب التنفيذ:** البدء بالمصادر الأقوى والأسهل استخراجًا في كل تصنيف (أولوية أولى)، ثم التوسّع تدريجيًا حسب العائد مقابل تكلفة الصيانة. قائمة المصادر المختارة بأولوياتها وطريقة استخراج كل مصدر موثقة في قسم نتائج التقييم أدناه وفي `sources.json`.

### معمارية التوسيع الكامل

بعد اكتمال تقييم وتصحيح المصادر، المشروع هيتوسّع لموقع فرص متكامل بخمسة أقسام مستقلة: مناقصات وممارسات، منح وتمويل، فعاليات، برامج، مسابقات. كل مصدر بيتحط في قسمه بس، وكل قسم بيتبع الاسكيما المقفولة بتاعته من غير أي لخبطة بين الأقسام.

**طبقات النظام:**
1. **سجل المصادر:** كل مصدر له سجل واحد فيه التصنيف، الرابط الصحيح لصفحة الإعلانات، نمط الاستخراج، إعدادات القائمة والتفاصيل والمرفقات، جدول الفحص، حالة الوصول، والأولوية. المصادر غير القابلة للاستخدام بتفضل موثقة بسبب الاستبعاد بدل ما تتحذف بصمت.
2. **الجلب:** عميل HTTP واحد بمهلات طويلة للمواقع البطيئة، إعادة محاولة للعطل المؤقت، احترام حدود المعدل، وتعامل موثق مع تحذيرات الشهادة على الدومينات الرسمية المتحقق منها فقط. لا تجاوز لتسجيل دخول أو CAPTCHA أو اشتراك.
3. **محركات الاستخراج حسب شكل الداتا:** جداول HTML، صفحات تفاصيل HTML، WordPress/API وJSON API، RSS/Atom، PDF نصي، PDF ممسوح وصور بـOCR، Excel/CSV، وWord. كل محرك بيطلع سجلات خام موثقة بمصدرها، والموقع الشاذ بس بياخد محوّل مخصص.
4. **الهيكلة لكل قسم:** وحدة مستقلة لكل تصنيف بتحوّل السجل الخام لصفوف اسكيما تصنيفه بالظبط، مع اختبار آلي بيتحقق إن الأعمدة وترتيبها مطابقة للقالب v1.7.0. البيانات الأصلية من الموقع ما بتتغيرش؛ القيم المجهولة بتفضل فارغة، والنسخة الخام محفوظة كدليل بجانب الصف المنظّم.
5. **منع التكرار:** بصمة لكل فرصة من الرابط الرسمي والمرجع والجهة والموعد وعنوان مُطبّع عربيًا وإنجليزيًا. التكرار داخل المصدر بيتلغي، وبين المجمّع والمصدر الرسمي بتتفضل نسخة المصدر الرسمي، والتأجيلات والاستدراكات بتتربط بأصلها بدل ما تبقى فرص مكررة.
6. **التخزين والبحث:** قاعدة بيانات لحالة فحص كل مصدر والفرص المستخرجة، وبحث نصي عربي وإنجليزي مع فلاتر القسم والقطاع ونوع الجهة والدولة والمدينة والموعد النهائي والأهلية.
7. **المراجعة والتصدير:** طابور مراجعة للحالات غير المؤكدة بدل إدخالها غلط، وتصدير JSON/Excel لكل قسم باسكيمته، مع إعادة فحص الأخطاء فقط زي المشروع الحالي.

**الاختبار:** اختبارات وحدة لكل محرك استخراج بعينات ثابتة من كل شكل داتا، واختبارات مطابقة الاسكيمات، واختبارات منع التكرار، واختبارات تكامل، ثم تشغيل فعلي وفحص حي لعينة من المصادر المختارة في كل قسم قبل التسليم. مفاتيح API بتتدخل من واجهة الموقع وقت التشغيل زي المشروع الحالي ومش بتتخزن في الكود أو ملفات النتائج.

### التصدير التراكمي للموقع الرئيسي (Append-Only)

الأداة دي خط إنتاج بيانات داخلي، ومرحلته الأخيرة تصدير ملف Excel باسكيما كل قسم لرفعه على الموقع الرئيسي العام. استيراد الموقع الرئيسي بيضيف الجديد ويرفض المكرر ومش بيحدّث الموجود، فالتصدير مصمم على الأساس ده:

- **قاعدة داخلية منفصلة عن اسكيمات التصدير:** كل فرصة لها معرّف داخلي ثابت، وسجل خام بمصدره ورابطه ووقت استخراجه والمحوّل/الموديل وبصمة الخام، وصف منظّم باسكيما قسمه.
- **دفعات تصدير تراكمية:** كل دفعة فيها بس السجلات المعتمدة اللي عدّت بوابات الجودة ولسه ما اتصدّرتش قبل كده. كل دفعة متسجلة في سجل تصدير (Export Ledger) برقم الدفعة ووقتها ومعرّفات السجلات وعددها وبصمة الملف. إعادة تصدير سجل اتصدّر ممنوعة افتراضيًا، ولا تتم إلا بتجاوز صريح موثق بتحذير في السجل.
- **بوابات جودة قبل التصدير:** حقول مطلوبة لكل قسم، منطق تواريخ، مبالغ رقمية وعملات معتمدة، قيم مقيدة دقيقة، رابط رسمي صالح، وحد اكتمال أدنى. اللي يفشل بيتحجز في طابور المراجعة بسبب واضح بدل ما يوصل لملف التصدير.
- **مفتاح التكرار في الموقع الرئيسي هو العنوان + الجهة:** الجهات لها سجل رئيسي بيربط الأسماء العربية والإنجليزية والبدائل باسم تصدير واحد، والعناوين بتتطبّع للمقارنة (تشكيل، ألف، ياء، تاء مربوطة، علامات ترقيم، مسافات، حالة أحرف) مع الحفاظ على العنوان الأصلي في الخام. قبل التصدير بيتم فحص العنوان+الجهة المطبّع ضد سجل التصدير وداخل الدفعة: التطابق الدقيق بيتمنع، وشبه المكرر داخل نفس الجهة بيروح مراجعة، والفرص المتكررة بنفس العنوان والجهة لكن بدورة أو موعد أو مرجع مختلف بتتعلّم صراحة كخطر رفض خاطئ لقرار المراجع على تفصيلة مميزة من بيانات المصدر، من غير اختراع أي بيانات.
- **دورة الحياة والتعديلات:** السجل بيتبع حالات جديد/معدّل/موعد ممدود/ملغي/منتهي. التعديل قبل التصدير بيندمج في السجل المنتظر، أما التعديل بعد التصدير فمش بيتصدّر كمكرر جديد؛ بيطلع في قائمة تنبيهات تعديل يدوي فيها السجل والحقول المتغيرة من القديم للجديد ودليل المصدر، عشان تتعدل يدويًا على الموقع الرئيسي.
- **صحة المصادر:** آخر نجاح، معدل نجاح، وشذوذ حجم النشر مقارنة بآخر فحص ناجح.

واجهات التصدير: `POST /api/sections/<category>/export-batch` لدفعة تراكمية، و`GET /api/export-ledger` لسجل الدفعات، و`GET /api/manual-alerts` لتنبيهات التعديل اليدوي.

### نتائج تقييم واختيار المصادر (2026-12-17)

اكتمل تقييم **400/400** مصدر من الدليل (189 مناقصات، 87 منح، 65 فعاليات، 53 برامج، 6 مسابقات)، وأُضيف Hot Information كمصدر مناقصات P1 مثبت عمليًا رغم غيابه عن الدليل. الاختيار reproducible بسكربت `synthesize.py` في مجلد التقييم: حجم موثق 30 + حداثة 15 + صلة بمصر 10 + وصول 15 + قابلية استخراج 15 + اكتمال اسكيما 5 + عدم تكرار 5 + صيانة 5، مع قواعد صارمة: فشل الوصول أو غياب قسم الإعلانات أو الإغلاق بتسجيل دخول/اشتراك = Exclude، و`None observed` مع صفر شهري = P3 مراقبة فقط، والمصادر المعتمدة على OCR أو الحماية من البوتات أو أهلية مصر غير المؤكدة سقفها P2. القيم غير المثبتة فضلت `Unknown`؛ المصدر غير المتاح مش صفر نشاط.

| القسم | P1 استخدام الآن | P2 محوّل+مراجعة | P3 مراقبة/يدوي | Exclude |
|---|---:|---:|---:|---:|
| المناقصات والممارسات | 45 | 26 | 51 | 68 |
| المنح والتمويل | 8 | 36 | 38 | 5 |
| الفعاليات | 3 | 12 | 42 | 8 |
| البرامج | 4 | 16 | 26 | 7 |
| المسابقات | 0 | 2 | 3 | 1 |

سجل المصادر التشغيلي في `sources.json` (P1+P2 مفعّلة، P3 معطّلة للمراقبة، Exclude خارج السجل وموثقة في الشيت والتقرير). الشيت المقيّم والمصحح وتقرير الأدلة مصدرًا مصدرًا في مجلد تقييم المصادر ونسخة التسليم `your_files/bdi-opportunities/`.

#### المناقصات والممارسات — المصادر المختارة P1/P2 وطريقة الاستخراج

| الأولوية | المصدر | النتيجة | Frequency | Count/Month | آخر نشر | Adapter | الجدول |
|---|---|---:|---|---:|---|---|---|
| P1 | SRC-109 Enabel public procurement | 94.5 | Weekly or more | 33 | 2026-12-16 | `wordpress_api` | daily |
| P1 | SRC-087 Zagazig University | 92.4 | Weekly or more | 12 | 2026-12-15 | `html_listing` | daily |
| P1 | SRC-107 EBRD client e-Procurement portal (ECEPP) | 91.4 | Weekly or more | 15 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-012 Beheira Water and Wastewater Company | 91.1 | Monthly | 14 | 2026-12-16 | `html_listing` | weekly |
| P1 | SRC-117 UN Global Marketplace (UNGM) | 91.0 | Weekly or more | 2147 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-HOT Hot Information (hotinformation.news) — ADDED, proven in existing scanner | 90.0 | Weekly or more | Unknown | Unknown | `wordpress_api` | daily |
| P1 | SRC-119 World Bank Group project procurement | 89.5 | Weekly or more | 550 | 2026-12-16 | `json_api` | daily |
| P1 | SRC-361 IFAD (International Fund for Agricultural Development) | 87.7 | Weekly or more | 26 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-113 GIZ global procurement | 87.5 | Weekly or more | 51 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-118 United Nations Development Programme (UNDP) | 87.5 | Weekly or more | 424 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-038 Helwan Engineering Industries | 84.6 | Weekly or more | 6 | 2026-11-23 | `html_listing` | daily |
| P1 | SRC-091 IOM Egypt procurement | 83.0 | Weekly or more | 8 | 2026-12-09 | `html_listing` | daily |
| P1 | SRC-359 UNOPS | 83.0 | Weekly or more | 154 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-055 Ministry of Electricity and Renewable Energy tender portal | 82.9 | Unknown | 19 | 2026-12-05 | `html_listing` | daily |
| P1 | SRC-049 Menoufia Governorate | 82.7 | Monthly | 2 | 2026-12-13 | `html_listing` | weekly |
| P1 | SRC-033 General Authority for Government Services — EONEPS | 82.2 | Weekly or more | 2 | 2026-11-30 | `html_listing` | daily |
| P1 | SRC-274 ILO Cairo Office | 81.8 | Weekly or more | 5 | 2026-12-15 | `html_listing` | daily |
| P1 | SRC-353 UNHCR Egypt | 81.7 | Monthly | 3 | 2026-11-27 | `html_listing` | weekly |
| P1 | SRC-115 Islamic Development Bank (IsDB) | 81.0 | Weekly or more | 8 | 2026-12-09 | `html_listing` | daily |
| P1 | SRC-083 Suez Canal Economic Zone | 80.7 | Monthly | 3 | 2026-12-16 | `html_listing` | weekly |
| P1 | SRC-352 UNICEF Egypt | 80.2 | Monthly | 2 | 2026-12-09 | `html_listing` | weekly |
| P1 | SRC-122 TendersMap | 79.3 | Monthly | 5 | 2026-12-10 | `html_listing` | weekly |
| P1 | SRC-071 Qalyubia Water and Wastewater Company | 79.0 | Unknown | 13 | 2026-11-17 | `html_listing` | daily |
| P1 | SRC-042 Industrial Development Authority (IDA) | 78.9 | Quarterly | 4 | 2026-12-14 | `html_listing` | weekly |
| P1 | SRC-063 New Mansoura University | 78.9 | Quarterly | 4 | 2026-11-29 | `html_listing` | weekly |
| P1 | SRC-106 Asian Infrastructure Investment Bank project procurement | 78.7 | Monthly | 3 | 2026-12-03 | `html_listing` | weekly |
| P1 | SRC-039 Helwan Foundries | 77.1 | Monthly | 1 | 2026-11-30 | `html_listing` | weekly |
| P1 | SRC-081 South Sinai Governorate | 77.1 | Monthly | 1 | 2026-11-18 | `html_listing` | weekly |
| P1 | SRC-040 Holding Company for Water and Wastewater | 76.5 | Weekly or more | 0 | 2026-09-29 | `wordpress_api` | daily |
| P1 | SRC-089 Life Makers Foundation Egypt | 76.1 | Unknown | 3 | 2026-11-29 | `json_api` | daily |
| P1 | SRC-112 FSD Africa procurement | 75.8 | Monthly | 5 | 2026-12-16 | `html_listing` | weekly |
| P1 | SRC-027 Egyptian Environmental Affairs Agency (EEAA) | 74.1 | Quarterly | 1 | 2026-11-19 | `html_listing` | weekly |
| P1 | SRC-079 Sohag University | 73.5 | Monthly | 0 | 2026-10-11 | `wordpress_api` | weekly |
| P1 | SRC-073 Red Sea Governorate | 71.1 | Occasional | 1 | 2026-12-06 | `html_listing` | weekly |
| P1 | SRC-047 Luxor Water and Wastewater Company | 70.5 | Monthly | 0 | 2026-10-25 | `html_listing` | weekly |
| P1 | SRC-059 Minya Water and Wastewater Company | 70.5 | Monthly | 0 | 2026-09-27 | `html_listing` | weekly |
| P1 | SRC-116 OPEC Fund for International Development | 70.1 | Monthly | 1 | 2026-12-02 | `html_listing` | weekly |
| P1 | SRC-074 Red Sea Ports Authority | 69.1 | Unknown | 2 | 2026-11-23 | `html_listing` | daily |
| P1 | SRC-064 New Urban Communities Authority | 67.0 | Monthly | 0 | 2026-04-09 | `html_listing` | weekly |
| P1 | SRC-020 Development and Reconstruction Studies Organization (DRSO) | 66.5 | Monthly | 0 | 2026-11-05 | `html_listing` | weekly |
| P1 | SRC-121 MangoFetch | 66.5 | Weekly or more | Unknown | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-357 Plan International | 65.6 | Unknown | 6 | 2026-12-03 | `wordpress_api` | daily |
| P1 | SRC-054 Ministry of Communications and Information Technology | 65.5 | Monthly | 0 | 2026-11-08 | `html_listing` | weekly |
| P1 | SRC-279 UN Jobs Network, consultancy search | 65.5 | Weekly or more | Unknown | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-053 Ministry of Civil Aviation | 64.5 | Monthly | 0 | 2025-12-17 | `html_listing` | weekly |
| P2 | SRC-011 Beheira Electricity Distribution Company | 93.3 | Weekly or more | 13 | 2026-12-10 | `rss` | weekly |
| P2 | SRC-005 Alexandria Passenger Transport Authority | 89.9 | Monthly | 12 | 2026-12-15 | `wordpress_api` | weekly |
| P2 | SRC-101 Danish Refugee Council (DRC) | 72.5 | Weekly or more | 9 | 2026-12-11 | `html_listing` | weekly |
| P2 | SRC-014 Cairo Governorate | 69.0 | Quarterly | 0 | 2026-10-07 | `html_listing` | monthly |
| P2 | SRC-337 Aswan University | 67.5 | Occasional | 0 | 2026-11-04 | `wordpress_api` | monthly |
| P2 | SRC-098 eProcure Egypt | 65.7 | Unknown | Unknown | 2026-12-15 | `html_listing` | weekly |
| P2 | SRC-085 TED Egypt search | 65.0 | Quarterly | 0 | 2026-06-08 | `html_listing` | monthly |
| P2 | SRC-363 Universite Francaise d'Egypte (UFE) | 64.5 | Quarterly | 0 | 2026-04-01 | `wordpress_api` | monthly |
| P2 | SRC-364 Health Insurance Organization - Cairo Branch | 64.5 | Occasional | 0 | 2026-11-01 | `html_listing` | monthly |
| P2 | SRC-090 GIZ Egypt eTender | 63.1 | Unknown | 0 | 2026-11-13 | `html_listing` | weekly |
| P2 | SRC-354 UNFPA Egypt | 61.5 | Unknown | 0 | 2026-10-18 | `html_listing` | weekly |
| P2 | SRC-025 Egyptian Electricity Holding Company | 58.5 | Occasional | 0 | 2026-01-28 | `html_listing` | monthly |
| P2 | SRC-076 Sharqia Governorate | 58.5 | Occasional | 0 | 2026-01-29 | `html_listing` | monthly |
| P2 | SRC-037 Giza Water and Wastewater Company | 56.5 | Weekly or more | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-060 Misr Petroleum Company | 54.0 | Unknown | 0 | 2026-10-04 | `image_ocr` | weekly |
| P2 | SRC-093 Hutchison Ports Alexandria (AICT) | 53.2 | Unknown | Unknown | Unknown | `wordpress_api` | weekly |
| P2 | SRC-096 American Chamber of Commerce in Egypt tender search | 53.0 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-057 Ministry of Military Production and affiliates | 50.7 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-102 Save the Children International tenders | 50.3 | Unknown | Unknown | 2026-12-08 | `html_listing` | weekly |
| P2 | SRC-278 Italian Chamber of Commerce in Egypt tenders | 49.3 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-041 Hydro Power Plants Generation Company | 47.5 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-068 Operational Unit for Development Assistance (OUDA) | 47.5 | Unknown | Unknown | Unknown | `wordpress_api` | weekly |
| P2 | SRC-094 INNODEV | 47.5 | Unknown | 0 | Unknown | `html_listing` | weekly |
| P2 | SRC-015 Cairo Metro | 45.9 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-032 Fayoum University | 45.5 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-187 DevelopmentAid | 45.5 | Unknown | Unknown | 2026-11-22 | `html_listing` | weekly |

#### المنح والتمويل — المصادر المختارة P1/P2 وطريقة الاستخراج

| الأولوية | المصدر | النتيجة | Frequency | Count/Month | آخر نشر | Adapter | الجدول |
|---|---|---:|---|---:|---|---|---|
| P1 | SRC-154 Opportunities for Youth | 91.5 | Weekly or more | 38 | 2026-12-16 | `wordpress_api` | daily |
| P1 | SRC-156 Terra Viva Grants Directory | 91.5 | Weekly or more | 33 | 2026-12-10 | `wordpress_api` | daily |
| P1 | SRC-189 fundsforNGOs | 90.5 | Weekly or more | 39 | 2026-12-16 | `wordpress_api` | daily |
| P1 | SRC-155 Global South Opportunities, Funding | 89.6 | Weekly or more | 21 | 2026-12-16 | `wordpress_api` | daily |
| P1 | SRC-153 Opportunity Desk, Grants | 86.5 | Weekly or more | 11 | 2026-12-15 | `wordpress_api` | daily |
| P1 | SRC-204 Science, Technology & Innovation Funding Authority (STDF) | 78.1 | Monthly | 1 | 2026-11-22 | `html_listing` | weekly |
| P1 | SRC-159 STGM Grant Announcements | 75.7 | Weekly or more | 3 | 2026-12-09 | `html_listing` | daily |
| P1 | SRC-134 Critical Ecosystem Partnership Fund (CEPF) | 75.1 | Monthly | 1 | 2026-11-20 | `html_listing` | weekly |
| P2 | SRC-151 U.S. Grants.gov | 92.5 | Weekly or more | 127 | 2026-12-16 | `html_listing` | weekly |
| P2 | SRC-174 American Research Center in Egypt (ARCE), Antiquities Endowment Fund | 66.5 | Occasional | 0 | 2026-11-15 | `html_listing` | monthly |
| P2 | SRC-133 IKI Small Grants | 64.5 | Occasional | 0 | 2026-11-15 | `html_listing` | monthly |
| P2 | SRC-146 Beyond Plastic Med (BeMed) | 64.5 | Occasional | 0 | 2026-09-30 | `wordpress_api` | monthly |
| P2 | SRC-150 Czech Embassy in Cairo Small Scale Projects | 64.5 | Occasional | 0 | 2026-09-20 | `html_listing` | monthly |
| P2 | SRC-192 Commonwealth Foundation grants | 64.5 | Occasional | 0 | 2026-09-23 | `wordpress_api` | monthly |
| P2 | SRC-195 Illegal Wildlife Trade Challenge Fund | 62.5 | Occasional | 0 | 2026-09-30 | `html_listing` | monthly |
| P2 | SRC-142 Women's Peace and Humanitarian Fund (WPHF) | 61.5 | Quarterly | 0 | 2026-11-09 | `wordpress_api` | monthly |
| P2 | SRC-144 British Council Egypt funding calls | 61.5 | Occasional | 0 | 2026-07-22 | `html_listing` | monthly |
| P2 | SRC-162 International Centre for Genetic Engineering and Biotechnology (ICGEB) | 61.5 | Quarterly | 0 | 2026-02-16 | `wordpress_api` | monthly |
| P2 | SRC-170 Elrha, Humanitarian Research and Innovation Grants | 61.5 | Occasional | 0 | 2026-11-02 | `html_listing` | monthly |
| P2 | SRC-179 Australian Embassy Cairo, Direct Aid Program | 61.5 | Occasional | 0 | 2026-08-31 | `html_listing` | monthly |
| P2 | SRC-180 PRIMA Mediterranean Research Grants | 61.5 | Quarterly | 0 | 2026-03-20 | `wordpress_api` | monthly |
| P2 | SRC-191 For9a | 61.3 | Unknown | Unknown | 2026-12-16 | `html_listing` | weekly |
| P2 | SRC-196 Mohamed bin Zayed Species Conservation Fund | 61.0 | Occasional | 0 | 2026-09-15 | `html_listing` | monthly |
| P2 | SRC-127 Arab Fund for Arts and Culture (AFAC) | 59.5 | Quarterly | 0 | 2026-04-15 | `html_listing` | monthly |
| P2 | SRC-194 Global EbA Fund small grants | 59.5 | Occasional | 0 | 2026-08-24 | `html_listing` | monthly |
| P2 | SRC-128 Culture Resource (Mawred) Production Awards | 58.5 | Occasional | 0 | 2026-08-17 | `html_listing` | monthly |
| P2 | SRC-141 Mama Cash | 58.5 | Occasional | 0 | 2026-08-20 | `html_listing` | monthly |
| P2 | SRC-169 British Library Endangered Archives Programme (EAP) | 57.5 | Occasional | 0 | 2026-09-04 | `html_listing` | monthly |
| P2 | SRC-206 GEF Small Grants Programme Egypt | 57.0 | Occasional | 0 | 2026-08-05 | `html_listing` | monthly |
| P2 | SRC-168 Honor Frost Foundation | 56.0 | Unknown | 0 | 2026-08-11 | `html_listing` | weekly |
| P2 | SRC-136 Darwin Initiative | 55.5 | Occasional | 0 | 2026-05-22 | `html_listing` | monthly |
| P2 | SRC-145 UNESCO International Fund for Cultural Diversity (IFCD) | 55.5 | Occasional | 0 | 2026-03-23 | `html_listing` | monthly |
| P2 | SRC-188 Global Affairs Canada, open calls | 53.5 | Weekly or more | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-124 Doria Feminist Fund | 52.5 | Occasional | 0 | 2026-09-07 | `html_listing` | monthly |
| P2 | SRC-129 Arab Council for the Social Sciences (ACSS) | 52.5 | Occasional | 0 | 2026-08-07 | `html_listing` | monthly |
| P2 | SRC-167 Endangered Languages Documentation Programme (ELDP) | 52.5 | Occasional | 0 | 2026-06-19 | `html_listing` | monthly |
| P2 | SRC-198 Grand Challenges Canada | 52.5 | Occasional | 0 | 2026-10-15 | `html_listing` | monthly |
| P2 | SRC-193 AmplifyChange grants | 52.0 | Occasional | 0 | 2026-05-21 | `html_listing` | monthly |
| P2 | SRC-199 GSMA Innovation Fund | 51.5 | Occasional | 0 | 2026-11-09 | `html_listing` | monthly |
| P2 | SRC-205 Academy of Scientific Research and Technology (ASRT) | 49.5 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-178 Canada Fund for Local Initiatives, Egypt | 48.5 | Occasional | 0 | Unknown | `html_listing` | monthly |
| P2 | SRC-177 Wellcome Research Funding | 46.4 | Unknown | 0 | Unknown | `html_listing` | weekly |
| P2 | SRC-157 naturefunding.org, Middle East | 45.8 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-147 Spencer Foundation Small Research Grants | 45.5 | Occasional | 0 | Unknown | `html_listing` | monthly |

#### الفعاليات — المصادر المختارة P1/P2 وطريقة الاستخراج

| الأولوية | المصدر | النتيجة | Frequency | Count/Month | آخر نشر | Adapter | الجدول |
|---|---|---:|---|---:|---|---|---|
| P1 | SRC-223 EgyptInnovate upcoming events | 96.5 | Weekly or more | 28 | 2026-12-16 | `html_listing` | daily |
| P1 | SRC-022 Egypt University of Informatics (EUI) — Events & Open Days | 81.9 | Monthly | 4 | 2026-12-01 | `html_listing` | weekly |
| P1 | SRC-304 YLY Union (Ministry of Youth and Sports) — Employment Fair | 65.1 | Unknown | 1 | 2026-11-21 | `html_listing` | daily |
| P2 | SRC-288 Alexandria University — Conferences and Seminars | 75.1 | Quarterly | 1 | 2026-12-12 | `html_listing` | monthly |
| P2 | SRC-300 Economic Research Forum (ERF) — Annual Conference & CFP | 66.5 | Occasional | 0 | 2026-10-29 | `wordpress_api` | monthly |
| P2 | SRC-303 FinTech Egypt (Central Bank of Egypt) — News & Events | 64.5 | Occasional | 0 | 2026-11-05 | `html_listing` | monthly |
| P2 | SRC-266 Zewail City of Science, Technology and Innovation — Events | 63.5 | Occasional | 0 | 2026-10-21 | `html_listing` | monthly |
| P2 | SRC-208 Bibliotheca Alexandrina — Events Calendar | 59.5 | Unknown | Unknown | 2026-12-15 | `html_listing` | weekly |
| P2 | SRC-289 Benha University — Conferences | 58.5 | Occasional | 0 | 2026-06-17 | `html_listing` | monthly |
| P2 | SRC-302 Egypt Forum (Cabinet NFPD) | 56.5 | Unknown | Unknown | 2026-10-01 | `html_listing` | weekly |
| P2 | SRC-287 Ain Shams University — Annual International Conference | 56.0 | Occasional | 0 | 2026-03-29 | `html_listing` | monthly |
| P2 | SRC-200 AUC Open Day | 48.0 | Occasional | 0 | Unknown | `html_listing` | monthly |
| P2 | SRC-290 German University in Cairo (GUC) — Conferences & Symposiums | 46.5 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-285 Cairo University — Faculty of Medicine (Kasr Al Ainy) Events | 45.5 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-301 National Radio Science Conference (NRSC / ASRT) | 45.5 | Unknown | 0 | Unknown | `wordpress_api` | weekly |

#### البرامج — المصادر المختارة P1/P2 وطريقة الاستخراج

| الأولوية | المصدر | النتيجة | Frequency | Count/Month | آخر نشر | Adapter | الجدول |
|---|---|---:|---|---:|---|---|---|
| P1 | SRC-230 AUC Venture Lab — Startup Accelerator | 65.5 | Unknown | 1 | 2026-11-28 | `html_listing` | daily |
| P1 | SRC-232 Flat6Labs Egypt (Accelerator & Ecosystem Programs) | 65.1 | Quarterly | 1 | 2026-12-13 | `html_listing` | weekly |
| P1 | SRC-231 AUC Venture Lab — Fintech Accelerator | 64.6 | Unknown | 1 | 2026-11-28 | `html_listing` | daily |
| P1 | SRC-043 Information Technology Industry Development Agency (ITIDA) programs | 64.0 | Unknown | 1 | 2026-12-01 | `html_listing` | daily |
| P2 | SRC-250 INJAZ Egypt — Start-Up Egypt & The Company Program | 63.5 | Unknown | Unknown | 2026-11-30 | `html_listing` | weekly |
| P2 | SRC-260 Acasia Group — REEFS Business Incubator (UNDP ERSI) | 63.5 | Occasional | 0 | 2026-09-22 | `html_listing` | monthly |
| P2 | SRC-243 Nahdet El Mahrousa — Incubator El Mahrousa | 61.5 | Occasional | 0 | 2026-06-23 | `html_listing` | monthly |
| P2 | SRC-262 AASTMT Entrepreneurship Center (Youth, Tourism, Supply Chain & Rally Incubators) | 61.5 | Occasional | 0 | 2026-06-29 | `html_listing` | monthly |
| P2 | SRC-267 enpact Egypt — Startup Haus Cairo | 61.5 | Occasional | 0 | 2026-02-16 | `wordpress_api` | monthly |
| P2 | SRC-084 Technology Innovation and Entrepreneurship Center (TIEC) programs | 60.0 | Unknown | 0 | 2026-11-01 | `html_listing` | weekly |
| P2 | SRC-252 MSMEDA — MSME Development & Financing Services | 60.0 | Unknown | Unknown | 2026-12-06 | `html_listing` | weekly |
| P2 | SRC-233 Flat6Labs Egypt — Circular Industry Support Program (Tadweer) | 59.5 | Occasional | 0 | 2026-09-13 | `html_listing` | monthly |
| P2 | SRC-239 EdVentures & Mastercard Foundation — EdTech Fellowship | 59.5 | Occasional | 0 | 2026-06-09 | `html_listing` | monthly |
| P2 | SRC-371 Orange Corners Egypt (Cairo, Upper Egypt & Nile Delta Hubs) | 58.9 | Unknown | Unknown | 2026-08-04 | `wordpress_api` | weekly |
| P2 | SRC-270 Startup Egypt — F&B Tech Accelerator | 58.0 | Occasional | 0 | 2026-06-16 | `html_listing` | monthly |
| P2 | SRC-261 Acasia Group & Dar Ventures — DarE Incubator | 57.0 | Unknown | 0 | 2026-09-24 | `html_listing` | weekly |
| P2 | SRC-253 Banque Misr — TEQDAR Fintech Accelerator | 48.0 | Unknown | 0 | 2024-12-15 | `html_listing` | weekly |
| P2 | SRC-257 Entlaq — Startup & Corporate Innovation Programs | 47.5 | Occasional | 0 | Unknown | `html_listing` | monthly |
| P2 | SRC-229 CREATIVA Innovation Hubs (MCIT / ITIDA) | 46.0 | Unknown | Unknown | Unknown | `html_listing` | weekly |
| P2 | SRC-263 Cairo University — FEPS Business Incubator Unit (FEPS BI) | 45.0 | Unknown | Unknown | Unknown | `html_listing` | weekly |

#### المسابقات — المصادر المختارة P1/P2 وطريقة الاستخراج

| الأولوية | المصدر | النتيجة | Frequency | Count/Month | آخر نشر | Adapter | الجدول |
|---|---|---:|---|---:|---|---|---|
| P2 | SRC-228 D-Prize | 61.0 | Occasional | 0 | 2026-09-14 | `html_listing` | monthly |
| P2 | SRC-277 Techne Summit | 50.0 | Unknown | 0 | Unknown | `html_listing` | weekly |

#### ملخص المستبعدة

إجمالي Exclude: 89 مصدر. التوزيع حسب الحالة: ACCESS FAILED: 46، PROCUREMENT SECTION NOT LOCATED: 32، SECTION NOT LOCATED: 7، PARTIAL REVIEW: 3، PUBLICATION DATES UNVERIFIABLE: 1. التفاصيل والسبب لكل مصدر في شيت `Selection` وتقرير الأدلة؛ الاستبعاد مش حذف صامت، وإعادة فحص يدوية ممكنة لو اتغير الوصول أو ظهر قسم إعلانات حقيقي.

#### تشغيل الـPipeline والتصدير

1. تثبيت الاعتماديات: `pip install -r requirements.txt` ثم تشغيل الموقع بـ`python run_local.py` (أو ملف التشغيل الحالي).
2. سجل المصادر بيتحمّل من `sources.json` وبيتحقق منه `registry.py`؛ أي مصدر جديد يدخل كإعداد (قسم، رابط مصحح، adapter، أولوية، جدول) مش كود جديد إلا لو شاذ فعلًا.
3. الفحص بيكتشف ويستخرج بالمحرك المناسب لشكل الداتا، وبيهيكل كل سجل في اسكيما قسمه المقفولة v1.7.0 بس، مع حفظ الخام والدليل ومنع التكرار وبوابات الجودة وطابور المراجعة.
4. التصدير للموقع الرئيسي دفعات تراكمية Append-Only: `POST /api/sections/<category>/export-batch` بيطلع بس المعتمد اللي عدّى الجودة ولسه ما اتصدّرش، وبيتسجل في Export Ledger؛ التعديلات بعد التصدير بتطلع تنبيهات تعديل يدوي من `GET /api/manual-alerts` ومش بتتصدّر كمكررات. مفتاح تكرار الموقع الرئيسي العنوان+الجهة، فالفحص قبل التصدير بيقارن العنوان والجهة المطبّعين ضد السجل وداخل الدفعة.
5. مفاتيح OCR/API بتتدخل من الواجهة وقت التشغيل فقط ومش بتتخزن في الكود أو النتائج.

#### التحقق الحي من الـAdapters وإعادة الترتيب (2026-12-17)

اتفحص 152 مصدر حيًا سجلًا بسجل: كل P1 الـ60 + كل P2 الأصليين 92 (38 درجة ≥60 ثم 54 الباقيين درجة <60)، مع إعادة محاولة MCIT وBritish Council Egypt وICGEB. النتيجة التراكمية: **55 verified / 78 needs-review / 19 blocked**. حسب القسم: مناقصات 31/31/9، منح 18/24/2، فعاليات 5/8/2، برامج 1/13/6، مسابقات 0/2/0. إعدادات كل مصدر (Selectors/API/Egypt filter) مكتوبة في `sources.json` مع `verification_status` و`auto_policy`، والتقارير في `docs/source-evaluation/adapter_verification_p1.txt` و`adapter_verification_p2_rest.txt`. مفيش P2 غير متحقق منه فاضل.

إعادة الترتيب على أساس العائد الموثق مش الدرجة الورقية: **P1 بقى 47، P2 بقى 55، P3 بقى 210، والمفعّل 94** (مناقصات P1=35، منح P1=8، فعاليات P1=4، برامج P1=0، مسابقات P1=0). من الـ54 الباقيين: 9 verified و32 needs-review و13 blocked، و20 بس فضلوا مفعّلين، و29 نزلوا P3، ومفيش ترقيات P1 من الشريحة دي لعدم إثبات عائد استثنائي نظيف.

- **ترقيات P2→P1 (4):** FinTech Egypt (فعاليات، 170 بطاقة مؤرخة)، GIZ Egypt eTender (JSON نظيف + بوابة تاريخ إغلاق)، UNFPA Egypt (قائمة خاصة + منع تكرار UNGM)، Grants.gov (API رسمي + فلتر مصر مثبت حيًا: 2 مقابل 785).
- **تخفيض/تعطيل P1:** دمج مصادر UNGM المكررة (IOM/ILO/UNICEF/UNHCR/UNOPS) في بحث UNGM مصر واحد SRC-117، MangoFetch (يكرر الأصول)، UNJobNet (وظائف فردية)، Enabel/AIIB/IsDB (عائد مصر صفر)، ITIDA وAUC Venture Lab (صفحات evergreen بلا cohort مؤرخ)، Flat6Labs وMCIT (محجوب/غير قابل للوصول حيًا)، fundsforNGOs إلى P2 معطّل (تصنيف WordPress المستخدم مش منح)، GIZ العالمي إلى P2.
- **تعطيل P2:** DRC وTED وCommonwealth Foundation (مصر غير مؤهلة) وINJAZ وNahdet El Mahrousa وAcasia/REEFS وTIEC.
- **أمثلة تحقق حي بعد الضبط:** Zagazig University من 3433 رابط ضوضاء إلى 564 مناقصة مؤهلة بفلتر عنوان، World Bank بفلتر `project_ctry_name=Egypt, Arab Republic of` رجّع 100 سجل مصر، STDF 5 منح، EgyptInnovate 14 فعالية، Grants.gov سجلين مؤهلين لمصر، FinTech Egypt 177 سجل.
- **حدود صادقة:** مصادر needs-review خاضعة لسياسة القرار التلقائي تحت (subset نظيف يعتمد، والباقي يتحجز تلقائيًا من غير مراجعة يدوية)؛ OCR لم يُختبر حيًا لعدم وجود مفتاح، فالسجلات المعتمدة على OCR غير الموثّق بتتحجز تلقائيًا. Flat6Labs اتفحص بمتصفح حي: صفحة مصر 14 بطاقة (2 ACTIVE و12 غير نشطة)، 3 بس مؤرخة وبلا مواعيد تقديم، وTadweer Cycle 1 انتهى 15 ديسمبر 2026 ولسه موسوم ACTIVE، فهو monitor/auto-held معطّل P3 ومفيش موعد مخترع. إعادة المحاولة: ICGEB تعافى واتحقق 4/4 واتفعل P2 بعد تصحيح رابط API ليشمل `content`، وMCIT وBritish Council Egypt لسه blocked من شبكة البيئة وفضلوا held معطّلين.

#### سياسة القرار التلقائي — لا مراجعة يدوية مطلوبة أبدًا

النظام بيقرر بنفسه لكل سجل (`decision.py`، قاعدة `auto-decision-v1`)، والتصدير بيشتغل من أوله لآخره بصفر قرارات بشرية:

- **اعتماد تلقائي `auto_approved`:** مصدر verified، أو مصدر needs-review سجلّه عدّى التصنيف التلقائي المشدّد لقسمه (كلمات إدراج القسم موجودة، لا علامات استبعاد مثل مزاد/نتيجة/ترسية/وظيفة/ختام، موعد نهائي موجود، ودليل مصر موجود لو المصدر محتاج فلتر مصر)، وكل بوابات الجودة عدّت (حقول مطلوبة لكل قسم — المناقصات لازم Deadline وSectors وفئة متقدمين — منطق تواريخ صارم مع تطبيع ISO، مبالغ/عملات/قيم مقيدة، رابط رسمي صالح)، واكتمال الحقول ≥80% وثقة ≥0.80، ولا خطر تكرار عنوان+جهة. القرار بيتخزن مع السجل: نسخة القاعدة، الثقة، الاكتمال، الأسباب، وحالة تحقق المصدر.
- **حجز تلقائي `auto_held`:** أي سجل مشكوك فيه (مصدر needs-review غير مصنّف نظيفًا، OCR غير موثّق، حقول ناقصة/متعارضة، شبه مكرر، منتهي الموعد، أهلية مصر غير مؤكدة) بيتحجز برّه التصدير بأسباب مقروءة آليًا، ومش بيتحوّل لمهمة مراجعة لحد، ومش بيوقف الدفعة. السجلات المحجوزة بتتعاد تقييمها تلقائيًا في الفحص الجاي أو محاولة التصدير الجاية لو الداتا أو المصدر اتحسنوا.
- **طابور المراجعة Audit بس:** `GET /api/review` بيعرض المحجوز تلقائيًا للتدقيق الاختياري (`manual_review_required: false`)؛ التجاوز اليدوي ممكن لكنه اختياري تمامًا ومش خطوة في التشغيل.
- **سياسات المصادر:** في `sources.json` كل مصدر متحقق منه له `auto_policy`: ‏43 verified مفعّل، 46 مفعّل بوضع subset (الجزء النظيف المؤرخ بس يعتمد تلقائيًا)، 5 مفعّل محجوز بالسياسة لعدم إثبات جزء نظيف مؤرخ، و54 محجوز معطّل، و4 verified معطّلين بعد إعادة الترتيب. مفيش تخفيض لمعيار الدليل عشان نزوّد العدد.
- **مسار واحد لكل التصدير:** نتائج Hot Information وكل نقاط تصدير الأقسام (Excel/JSON/CSV) بتعدي على نفس المخزن وبوابات الجودة ومنع التكرار وسجل التصدير؛ مفيش مسار Excel بي bypass. الصفوف غير الصالحة في ملف Hot Information بتروح ورقة `Review` بأسباب الحجز التلقائي والصفوف الصالحة بتتصدّر عادي.
- **قيم غير مذكورة تفضل Unknown:** لا لغة افتراضية ولا عملة افتراضية، والدولة مش بتستنتج من العملة لوحدها؛ أي استنتاج بدليل جهة/عنوان بيتميّز في Custom Fields كمستنتج مش كحقيقة مصدر.



#### إضافة مصادر دعوات مؤرخة — برامج ومسابقات ومنح (2026-12-20)

فحص حي لفرص مصرية مفتوحة أظهر أن أضعف قسمين (برامج/مسابقات) كانا يفوّتان دعوات مؤرخة لأن صفحاتها لم تكن مسجلة أو كانت صفحات تعريفية بلا موعد. أُضيفت 8 مصادر دعوة مؤرخة (SRC-372 إلى SRC-379) كإعدادات `html_detail`، واتُّخذ قرار كل مصدر من اختبار استخراج حي عبر مسار الـpipeline الفعلي في نفس اليوم، من غير مراجعة يدوية ومن غير أي موعد مخترع:

| المصدر | القسم | الموعد المثبت | نتيجة الاختبار الحي | السياسة |
|---|---|---|---|---|
| SRC-372 TIEC Tech Gateway: Japan 2027 | برامج | 2026-12-22 (صفحة TIEC الرسمية + خبر MCIT) | الجلب فشل مرتين من شبكة البيئة (حجب TIEC/MCIT المعروف)، 0 سجل | P2 مفعّل monitor، محجوز تلقائيًا (blocked) |
| SRC-373 AUC Venture Lab Cycle 28 | برامج | 2026-12-29 (إعلان رسمي؛ الصفحات التعريفية بلا موعد) | سجل واحد، موعد صحيح، الوصف ملوث بنص منشورات ذات صلة | P2 مفعّل، محجوز بالسياسة |
| SRC-374 GIZ Venture Ready Cohort 2 | برامج | 2026-12-31 (المنوفية والجوار) | سجل واحد اعتُمد تلقائيًا | P2 مفعّل verified |
| SRC-375 Dash AI (Startup Factory × Orange) | برامج | 2027-01-05 | سجل واحد اعتُمد تلقائيًا | P2 مفعّل verified |
| SRC-376 UNDP Egypt Green Transition | برامج | 2027-01-09 (إعلان رسمي؛ صفحة UNDP رجّعت 403 وبلا موعد تقديم) | سجل واحد اعتُمد تلقائيًا | P2 مفعّل subset |
| SRC-377 Rally Egypt Competition 2027 | مسابقات | 2027-01-15 | سجل واحد محجوز: أرقام الجوائز متعارضة بين المنشورات الرسمية فلا تُزرع قيمة Prize | P2 مفعّل subset |
| SRC-378 FMCG Growth Accelerator Egypt 2027 | برامج | 2026-12-24 | سجل واحد، موعد صحيح، الوصف ملوث بنص منشورات ذات صلة | P2 مفعّل، محجوز بالسياسة |
| SRC-379 develoPPP Ventures Egypt | منح | 2026-12-31، تمويل مطابق حتى €100,000 | سجل واحد محجوز: حقول المنحة الإلزامية (قطاع/رابط جهة/دول) غير مهيكلة بعد | P2 مفعّل، محجوز بالسياسة |

- **استخراج الموعد المسمّى:** أُضيف لمحرك `html_detail`/القوائم استخراج قاعدي للمواعيد المرتبطة بوسم صريح فقط (Application Deadline / Applications close / Apply by / آخر موعد...) بأسماء شهور إنجليزية وعربية وتطبيع ISO، والأقرب في النص يكسب حتى لا يطغى تاريخ منشورات ذات صلة لاحق على موعد الإعلان. الموعد بلا سنة لا يُستخدم إلا إذا حمل إعداد المصدر `deadline_year` موثقًا بالدليل في `sources.json`؛ السنة لا تُخمّن أبدًا، وتواريخ الفعاليات/النشر لا تُستبدل بالموعد النهائي.
- **الأعداد بعد الإضافة:** السجل **320 مصدرًا، المفعّل 102**؛ الأولويات **P1=47، P2=63، P3=210**. حسب القسم: مناقصات 122 (مفعّل 47)، منح 83 (34)، فعاليات 57 (9)، برامج 52 (10)، مسابقات 6 (2). البرامج والمسابقات ما زالت بلا P1 موثّق؛ لم يُخفّض معيار الدليل.
- الجداول التفصيلية أعلاه ما زالت تعرض الاختيار الورقي الأولي قبل التحقق الحي كما هي، بانتظار قرار دمج الجداول الحالية وتعليم القديمة تاريخية؛ هذا الملحق هو الحالة الحالية للإضافة فقط.

#### تبسيط الشاشة والمجمّعات الافتراضية (2026-12-20)

قرار المستخدم: النظام معقد أكثر من المطلوب؛ الواجهة الافتراضية شاشة واحدة بسيطة (إعدادات + نتائج + زرار ابدأ الفحص، Light/Cairo/RTL) والمعيار مصادر مجمّعة واسعة زي Hot Information، ومواقع الجهة الواحدة (مياه البحيرة وغيرها) خارج الافتراضي وتفضل احتياط/تحقق. الصفحات المتقدمة (Dashboard/AI KPI/المستخدمون وفاحص Hot على `/hot`) روابط صغيرة.

اختبار حي لكل مرشح «يحتاج اختبار» عبر `pipeline.run_source` في نفس اليوم، بدون AI:

| القسم | المجمّع | الدليل الحي | الحكم |
|---|---|---|---|
| مناقصات | FreeTender Egypt | 18–19 سجل، 12 جهة، 17 موعد مستقبلي، 0 معتمد (فئة المتقدمين غير منشورة) | افتراضي مثبت الاكتشاف، P2 مفعّل بإعدادات مضبوطة |
| مناقصات | MangoFetch | 25 سجل، 10 منتهية، 12 عنوان يكرر FreeTender | monitor محجوز، مش افتراضي |
| منح | For9a عربي | 15 سجل، 7 مواعيد مستقبلية، دليل مصر 5/15، 0 معتمد | monitor محجوز |
| منح | For9a + فلتر مصر | 7 سجلات، 1 مؤرخ، قديم/مصنف غلط | مرفوض كافتراضي |
| فعاليات | Entasher / Gludo / TradeFairDates | 9 / 12 / 24 فعالية مصرية نظيفة الاكتشاف، تاريخ/مكان غير مهيكل كاملًا | monitor محجوز (Gludo SRC-384 مسجل) |
| فعاليات | EventsEye | عناوين منتفخة وتواريخ منتهية/غير مؤكدة | مرفوض كافتراضي، اكتشاف فقط |
| برامج | EgyptInnovate Challenge / MENA Startup Digest | 24 سجل مصري بلا مواعيد مستخرجة / 10 سجلات مصر 2/10 وتلوث موعد | monitor محجوز (SRC-383/SRC-380 مسجلان معطّلين) |
| برامج | VC4A / For9a مصر | 0 دليل مصر / لا فئة حاضنات | مرفوض كبرامج افتراضية |
| مسابقات | For9a / NextDars | 15 سجل 13 موعد مستقبلي دليل مصر 2/15 / 17 سجل 11 مسابقة مصرية بلا سنة | monitor محجوز (SRC-382/SRC-381 مسجلان معطّلين) |
| مسابقات | Opportunity Desk Contests | 20 سجل، ~10 منتهية، 0 دليل مصر | مرفوض كافتراضي مصري |

- **منع التكرار عبر المجمّعات مثبت حي:** تشغيل FreeTender (18) ثم MangoFetch على نفس المخزن أعطى 10 مكرر بعنوان+جهة من 25.
- **بوابة تاريخ عند القرار:** `decide()` بقى يحجز أي موعد/بداية منتهية بسبب `expired:` بدل الاكتفاء ببوابة التصدير.
- **استخراج حقول لكل مصدر:** إعدادات `field_selectors` (منها `time[datetime]@datetime`) و`field_patterns` و`detail_root_selector` لمنع تلوث كروت «ذات صلة»؛ قيم من الصفحة فقط، لا استنتاج.
- **الأعداد بعد التسجيل:** السجل **325 مصدرًا، المفعّل 103** (FreeTender فُعّل؛ المرشحون الجدد معطّلون monitor). البرامج والمسابقات لسه بلا مجمّع افتراضي مثبت وبلا P1؛ لم يُخفّض معيار الدليل.
- الجداول القديمة أعلاه كما هي بدون حذف، بانتظار قرار الدمج/التعليم التاريخي.

#### إثراء حقول المجمّعات والاعتماد التلقائي (2026-12-20)

إثراء قاعدي من صفحات التفاصيل (`enrichment.py`، بدون AI وبدون أي مفتاح): منظمة/موعد/قطاع/فئة متقدمين للمناقصات من نص عربي مُسمّى ونوع الإعلان، منظمة/دولة مؤهلة/قطاع/رابط مموّل للمنح بدليل أهلية مصر صريح فقط، تاريخ بدء/مكان/منظّم للفعاليات من بيانات EgyptInnovate المضمّنة، وموعد/منظّم/جائزة للبرامج والمسابقات. eProcure بقى يُقرأ من Inertia props (كان 0 سجل). لا قيم مخترعة؛ الناقص يتحجز تلقائيًا، والبوابات والاسكيمات المقفولة ومنع التكرار بعنوان+جهة وبوابة الانتهاء كما هي.

مصفوفة حية كاملة للـpresets في نفس اليوم (اكتشاف/معتمد تلقائيًا/محجوز):

| القسم | المجمّع | اكتشاف | معتمد | أهم أسباب الحجز |
|---|---|---:|---:|---|
| مناقصات | Hot Information | 100 | 0 | الموعد/التفاصيل داخل صورة الإعلان فقط — يحتاج OCR بمفتاح المستخدم في الواجهة |
| مناقصات | TendersMap | 50 | 4 | فئة متقدمين/منظمة غير مُسمّاة، 29 منتهية |
| مناقصات | eProcure Egypt | 10 | 10 | — |
| مناقصات | FreeTender Egypt | 18 | 12 | فئة متقدمين غير مثبتة، علامة استبعاد، موعد مفقود |
| منح | Opportunity Desk | 100 | 0 | أهلية مصر غير مؤكدة 98، منتهية 77 |
| منح | Opportunities for Youth | 100 | 2 | أهلية مصر غير مؤكدة 90 |
| منح | Global South Opportunities | 100 | 0 | أهلية مصر غير مؤكدة 89 |
| منح | naturefunding | 83 | 7 | دولة مؤهلة/موعد/رابط مموّل ناقص، منتهية 31 |
| فعاليات | EgyptInnovate Events | 14 | 7 | 6 منتهية |
| برامج | EgyptInnovate Challenge | 24 | 3 | 12 منتهية، منظّم/موعد مفقود |
| مسابقات | NextDars | 17 | 1 | جائزة/موعد مفقود |
| مسابقات | For9a Competitions | 15 | 2 | علامة استبعاد، جائزة مفقودة |

- البرامج والمسابقات بقى ليها preset افتراضي مثبت بالإثراء الحي (EgyptInnovate Challenge وNextDars وFor9a Competitions فُعّلت بسياسة subset)؛ الأعداد: السجل **325 مصدرًا، المفعّل 106**.
- For9a منح عربي يفضل monitor محجوز: رابط التقديم خلف تسجيل For9a فلا رابط جهة رسمي منشور، وأهلية مصر غير مثبتة لأغلب السجلات.
