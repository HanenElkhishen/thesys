# The System

نظام داخلي متكامل (Data Pipeline) لجمع الفرص من مصادر متعددة: مناقصات وممارسات، منح وتمويل، فعاليات، برامج وحاضنات ومسرّعات، ومسابقات. النظام بيستخرج البيانات من كل مصدر حسب شكلها (HTML وجداول وAPI وRSS وPDF وصور OCR وExcel وWord)، وينظّفها ويمنع تكرارها، ويراجع جودتها، وبعدين يصدّرها ملفات Excel باسكيما كل قسم لرفعها على الموقع الأساسي للشركة.

بدأ النظام كفاحص لإعلانات Hot Information بواجهة عربية مبنية ببايثون وFlask، ولسه بيحتفظ بقدرة فحص إعلانات Hot Information أو ملفات الإعلانات المرفوعة: بيفحص كل صور الإعلان حتى لو عنوانه مكتوب فيه «مزايدة»، والاستخراج المنظّم بيفصل المناقصات والممارسات إلى صفوف مستقلة وبيستبعد المزايدات من التصدير.

## تشغيل المشروع

### Windows بدبل كليك

1. نزّل المشروع كامل من **Code → Download ZIP** في GitHub، وفك الضغط في مجلد تقدر تكتب فيه.
2. افتح `Run-Scanner.bat` بدبل كليك. الملف بيجهّز بيئة `.scanner-venv` جوه مجلد المشروع، وPowerShell بيثبّت المكتبات المطلوبة فيها. أول مرة محتاجة إنترنت لتنزيل المكتبات. لو Python مش موجود و`winget` متاح، الملف يحاول يثبّت Python 3.12 لحسابك.
3. الموقع هيفتح تلقائيًا في متصفحك على `127.0.0.1` من غير VS Code. لو المتصفح ما فتحش تلقائيًا، انسخ العنوان من نافذة التشغيل. سيب نافذة التشغيل مفتوحة، واضغط `Ctrl+C` فيها لما تحب توقف الموقع. لو المنفذ 3000 مشغول، الملف يختار منفذ محلي متاح ويطبع عنوانه.

فحص الصور بيحتاج اتصال بالإنترنت ومفتاح OCR تختاره من الواجهة. لو التشغيل فشل، النافذة بتفضل مفتوحة عشان تقدر تقرأ رسالة الخطأ. لو تثبيت Python التلقائي غير متاح على جهاز الشركة، ثبّت Python 3.10 أو أحدث من [Python.org](https://www.python.org/downloads/windows/).

### التشغيل من سطر الأوامر

يتطلب Python 3.10 أو أحدث.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python app.py
```

على Windows باستخدام PowerShell، فعّل البيئة بالأمر ` .\.venv\Scripts\Activate.ps1` بعد إنشائها، أو استخدم ` .\.venv\Scripts\python.exe` بدل `python` لتثبيت المتطلبات والتشغيل.

افتح [http://127.0.0.1:3000](http://127.0.0.1:3000). تقدر تغيّر المنفذ عن طريق متغير البيئة `PORT`.

## مفتاح OCR وتشغيل دفعة

1. اختار مزوّد قراءة الصور واستخدم مفتاحه من القائمة التالية.
   - **Google AI Studio (Gemini)** بيستخدم `gemini-3.6-flash` للاستخراج وفصل العمليات. لو شغّلت Gemini بمفتاح واحد وحصل عطل مؤقت، الفحص يقدر يكمل على `gemini-3.5-flash-lite`. أنشئ المفتاح من [Google AI Studio](https://aistudio.google.com/apikey).
   - **OpenRouter** بيستخدم `nvidia/nemotron-3.5-super-vl:free` للنص الحرفي والاستخراج المنظّم. أنشئ المفتاح من [OpenRouter](https://openrouter.ai/keys).
   - **Google Cloud Vision** بيستخدم Document Text Detection. فعّل [Vision API والفوترة](https://cloud.google.com/vision/docs/setup) في مشروع Google Cloud وأنشئ مفتاحه.
2. حط المفتاح داخل خانة المفتاح في الواجهة. طلب الفحص بيستخدمه وقت التشغيل، وملف النتائج خالي من بيانات المفتاح.
3. اختار طريقة الفحص. تقدر تفحص اليوم بالكامل أو إعلان واحد من أرشيف التاريخ، تفتح إعلان واحد بالرابط، ترفع صورة أو PDF، أو تفحص دفعة حسب رقم الصفحة. «عرض إعلانات التاريخ» بيعرض أرشيف الإعلانات بتوقيت القاهرة من غير مفتاح API.
4. اضغط «ابدأ الفحص» ثم «تنزيل JSON» أو «تنزيل Excel» لنتائج الاستخراج المنظّم. تقدر تنزّل النتائج المتاحة أثناء الفحص أو بعده. لو المتصفح منع التنزيل، اضغط «عرض JSON» ثم «نسخ» عشان تحفظه يدويًا.

لو الاتصال انقطع أثناء الفحص، الصفحة بتحاول تتصل تاني وتكمّل عرض النتائج. لو المحاولات انتهت، اضغط «متابعة الفحص» أو افتح الصفحة تاني في نفس التبويب. متابعة الفحص بتحتاج إن نفس السيرفر يفضل شغال والنتيجة تكون لسه متاحة في ذاكرته.

من «مزوّدون بدلاء» تقدر تضيف لحد 3 بدائل بمفاتيح مختلفة. عند العطل أو حدّ الاستخدام، الفحص بيحاول نفس الصورة بالمزوّد التالي، وبيبدأ بالمزوّد اللي نجح عند معالجة الصورة التالية. فيه فاصل ثانية على الأقل بين كل صورتين وبين محاولات نفس الصورة. المفاتيح بتتستخدم وقت الطلب وملف النتائج خالي منها.

في وضع «نص حرفي»، ملف النتائج بيسجّل المزوّد والموديل المستخدم. كل نتيجة فيها عنوان الإعلان ورابطه ورابط الصورة وتاريخ النشر لو متاح، بالإضافة إلى النص المستخرج وحالة المعالجة. الحالات هي `ok` للنص المستخرج، و`no_text` عند غياب نص مؤهل، و`partial` لو جزء من الصورة محتاج مراجعة، و`error` لو الفحص تعذّر. لو كل المزوّدين غير متاحين، تقدر تنزّل النتائج اللي اتجمعت. الصور بتتحمل في الذاكرة أثناء المعالجة، والمشروع بيشتغل من غير داتا بيز.

في وضع «استخراج منظّم لقالب الاستيراد»، كل عملية عنصر مستقل في JSON وصف مستقل في ورقة `Opportunities` بأعمدة القالب الـ 27. الخانات المجهولة بتظهر فارغة. تاريخ التقديم بصيغة `YYYY-MM-DD`، وقيمة التأمين الابتدائي رقم وعملته في حقل مستقل. التطبيق بيحط رابط الصورة في `Official Documents`، واسم الملف في `Source File (invisible)`، ورابط الإعلان في `Aggregator Link (invisible)`، واسم عرض الوثيقة في `Official Document Names`. حقل `Organization Type` بيستخدم نفس القيم في الملفين (`Government`، `Ngo`، `Institutional Donor`، `Private`). ملف Excel بيشمل قوائم الاختيار لنوع الجهة ونوع الموعد وعملة التأمين. تقدر تنزّل قالب JSON فارغ من المسار `/opportunity-import-template.json`.

عمودا `Description` و`Description (Arabic)` في JSON وExcel بيصدروا الوصف في سطر واحد لكل عملية، بحقول الإعلان الموجودة بالترتيب، وفاصل ` | ` بين الحقول، والمواعيد بصيغة `YYYY/MM/DD`. الوصف في السايت بيظهر كفقرة عادية. اضغط «نسخ للخلية» بجانب العملية، وافتح خلية Excel للتحرير عشان تلصق عنوان العملية ووصفها في نفس الخلية.

`organization_reference.json` هو المرجع الثابت لتصنيف الجهات المعروفة. التطبيق بيدوّر أولًا بالاسم العربي، وبعده الاسم الإنجليزي، وبيستخدم التصنيف الأساسي المحفوظ لو لقى تطابقًا. الأنواع الإضافية محفوظة في المرجع، وحقل `Organization Type` في التصدير بيحمل نوع واحد لكل عملية. الجهات خارج المرجع بتتصنّف حسب بيانات الإعلان لو النوع واضح.

`Eligible Applicant Category` بيتصنّف لكل عملية حسب شروط الأهلية المنشورة، أو حسب صفة المتقدم التي يدعمها نطاق العمل لو الشروط ساكتة. القيم المعتمدة بالترتيب هي `Company`، `Individual`، `Ngo`، `Institute`. التركيبات بتظهر في JSON وExcel بفاصل `;` من غير مسافات، و«ملخص فئات المتقدمين» بيعرض عدد صفوف كل تركيبة.

التوريد التجاري العادي والمنشأة الفردية المسجلة لما تتقدم بصفتها التجارية يندرجوا تحت `Company`. `Individual` للأفراد اللي بيتقدموا بصفتهم الشخصية، و`Ngo` للجهات غير الربحية لما تكون مؤهلة للتقديم، و`Institute` للمؤسسات الأكاديمية أو البحثية أو المتخصصة اللي بتتقدم بصفتها المؤسسية. كل فئة إضافية تحتاج دليل مستقل من الإعلان. لو الأهلية فضلت غير واضحة، العملية بتظهر للمراجعة في نتائج الفحص وتخرج من ملفات الاستيراد. [قواعد تصنيف الأهلية](applicant_eligibility.py)

`Sectors` في التصدير المنظّم يستخدم الـ22 قطاع المعتمدين من BDI. التصنيف مبني على السلع أو الخدمة أو الأعمال الفعلية لكل عملية، وبيبدأ بالقطاع الأساسي. الأصناف المكتبية العادية تُصنّف تحت `General Goods & Supplies`، وأعمال النظافة والحراسة تحت `Maintenance & Facility Services`، وطباعة محتوى جاهز تحت `Packaging, Printing & Labeling`. تعدد القطاعات يحتاج دليل من نطاق العملية.

حقلا JSON وExcel بيكتبوا القيم الإنجليزية المعتمدة مفصولة بـ`;` من غير مسافات أو تكرار. قائمة Excel بتعرض القيم الـ22. التطبيق بيطلب دليل نصي لكل قطاع من عنوان العملية أو موضوعها، وبيظهر العملية في تفاصيل الفحص للمراجعة لو النطاق مش واضح أو دليل التصنيف ناقص. العمليات دي تتشال من ملفات الاستيراد، وتفاصيل المراجعة بتظهر في نتائج الفحص. [قواعد Sectors](tender_sectors.py)

`Application Method` بيطلع `Offline` للتقديم الورقي، و`Online` للتقديم الإلكتروني بما فيه إرسال العطاء بالإيميل، و`Hybrid` لو الإعلان بيحدد الطريقتين للتقديم.

## رابط الجهة المعلنة (Organization Link)

التطبيق بيطابق الاسم العربي أو الإنجليزي والأسماء البديلة مع دليل الجهات، ويكتب الاسم الرسمي في عمود `Organization` عند التطابق. دليل الجهات مبني على ملف `organizations-reference.xlsx`. [دليل الجهات](organization_directory.json)

لو الإعلان موضّح التسلسل الإداري، أسماء الجهات بتظهر من الجهة الأم لحد الوحدة المعلنة. مثال صرف جنوب المنيا في العمودين العربي والإنجليزي بالترتيب ده: الوزارة، ثم هيئة مشروعات الصرف، ثم الإدارة العامة لصرف جنوب المنيا.

حقل `Organization Link (if exists)` في JSON وExcel بيستخدم أول رابط شغّال بالترتيب ده:

1. صفحة المناقصات الرسمية المعروفة للجهة المعلنة.
2. الرابط المطبوع في الإعلان لو نطاقه يطابق موقع الجهة.
3. الصفحة الرئيسية للموقع الرسمي للجهة.
4. رابط مطبوع على نطاق مختلف أو غير مسجّل لو أمكن التحقق من هوية الجهة على الموقع.
5. الموقع الرسمي للجهة الأم لو التبعية مؤكدة وتعذّر الوصول لرابط موثوق للجهة المعلنة.

التبعية ممكن تتحدد من دليل الجهات أو من اسم الجهة الأم المكتوب صراحة في التسلسل، زي «حي الساحل - محافظة القاهرة». روابط منصات التواصل زي فيسبوك ولينكدإن مستبعدة. لو التحقق فشل لكل الاختيارات، الخانة بتفضل فاضية. نتيجة التحقق بتتخزن مؤقتًا لتقليل الطلبات المتكررة. رابط صفحة نشر الإعلان بيتسجّل بشكل مستقل في `Aggregator Link (invisible)`. [قواعد التحقق](organization_links.py)

**مثال مياه الإسكندرية.** الفحص يفضّل صفحة مناقصات شركة مياه الشرب بالإسكندرية ثم موقعها الرسمي. لو الاتنين غير متاحين، يستخدم موقع الشركة القابضة لمياه الشرب والصرف الصحي بعد التأكد من التبعية. [صفحة مناقصات مياه الإسكندرية](https://www.alexwater.com.eg/2016/tender) · [موقع الشركة القابضة](https://www.hcww.com.eg/)

## فحص أرشيف اليوم والإعلانات المختلطة

- لفحص إعلان مباشرة، اختار **رابط إعلان** من «طريقة الفحص» والصق رابط صفحة الإعلان على Hot Information، أو اختار **رفع ملف إعلان** وأرفق صورة JPG أو PNG أو WebP أو PDF. ابدئي الفحص بعد اختيار المزوّد وإدخال مفتاحه. الطريقتين بتشتغلوا على الإعلان المحدد من غير اختيار تاريخ أو فحص الأرشيف.
- لفحص لقطة شاشة، اضغطي **رفع صورة الإعلان (Screenshot)** في نموذج الفحص، أو الصق الصورة بـ `Ctrl+V` أو `⌘+V`. بعد ما يظهر اسم الملف، ابدئي الفحص.
- الحد الأقصى للرفع 12 ميجابايت، وPDF لحد 30 صفحة. التطبيق بيقرأ صفحات PDF واحدة واحدة، وبيكتب اسم الملف في عمود المصدر. رابط الإعلان وتاريخ نشره يُسجلوا عند توفرهم من صفحة الإعلان. التصدير بيحافظ على نفس أعمدة JSON وExcel.
- من «حسب تاريخ النشر»، اختار «فحص اليوم بالكامل» لكل إعلانات التاريخ ده، أو «فحص إعلان واحد» ثم اختار اسمه من القائمة. تغيير التاريخ يمسح اختيار الإعلان القديم ويحمّل إعلانات اليوم الجديد. السيرفر بيتأكد إن الإعلان المختار موجود في أرشيف نفس اليوم، وبيفحص صوره فقط. التصدير بيستخدم نفس أعمدة JSON وExcel في الوضعين.
- **عرض إعلانات التاريخ** يعرض كل صفحات أرشيف اليوم بتوقيت القاهرة من تصنيفات المناقصات وقيد الموردين والطلبات الحصرية. العدد في الواجهة هو عدد الإعلانات المطلوب فحصها. وصف النوع في القائمة مبني على عنوان الإعلان وملخصه لحد ما تبدأ مراجعة الصور.
- الفحص يفتح صفحات الإعلانات حتى لو عنوانها «مزايدة» أو اسم جهة من غير نوع واضح. يراجع الصور المضمّنة ومرفقات الصور، ويفضّل الصورة الأصلية لو الصورة المصغّرة بتشير لها. لو نفس رابط الصورة ظهر أكتر من مرة، يعيد استخدام نتيجة قراءته في نفس الفحص.
- Gemini وOpenRouter بيفصلوا العمليات داخل كل صورة. المناقصات والممارسات بتظهر كل واحدة كعملية مستقلة، والمزايدات بتتستبعد من التصدير. وضع «نص حرفي» مع المزوّدين دول بيعرض نص العمليات المؤهلة بعد فصلها. Google Cloud Vision بيقرأ النص مباشرة ويحيل النص المختلط أو غير الواضح للمراجعة.
- لو تحميل الصفحة أو الصورة فشل بسبب عطل مؤقت، التطبيق يعيد الطلب لحد مرتين إضافيتين. لو الصورة غير مقروءة أو المقروء منها جزئيًا، يجرب الاستخراج تاني ويحتفظ بالعمليات المكتملة. التفاصيل بتوضح الصور اللي لسه محتاجة مراجعة. لو الصورة واضحة وفيها مزايدات فقط، الحالة بتوضح إن مفيش مناقصات أو ممارسات.
- أعمدة التصدير المنظّم وترتيبها ثابتة في JSON وExcel. للاختبار شغّل `python -m unittest discover -v`. الاختبارات بتغطي حدود اليوم وتقسيم صفحات الأرشيف، وإعلانات المزايدات المختلطة، والصور غير المقروءة، وإعادة المحاولة، وتطابق أعمدة التصدير.

## تنزيل التأجيلات والاستدراكات وإعادة الطرح

بعد **الاستخراج المنظّم**، زر **تحميل التأجيلات والاستدراكات وإعادة الطرح** ينزّل ملف Excel مستقل بالعمليات المنشورة في نتائج الفحص. لو اخترتي تاريخ، الملف يضم التأجيلات والاستدراكات وإعادة الطرح المستخرجة من إعلانات ذلك اليوم. الزر يظهر عند وجود نتيجة واحدة على الأقل في الملف، ويفضل مخفي لو الفحص ما جابش نتائج من الأنواع دي. لو الفحص ما اكتملش، الواجهة بتوضح إن النتيجة جزئية.

الملف فيه نفس الأعمدة الـ27. رابط صفحة الإعلان في `Aggregator Link (invisible)`، ورابط صورته في `Official Documents`، والرابط المباشر للفرصة الأصلية في `Tender URL` لو اتذكر في الإعلان أو لو التطبيق تحقق من مطابقة الصفحة الأصلية. في خلية Official Documents تظهر روابط صور وصفحات الإعلانين المتاحة، كل رابط في سطر. الضغط على الخلية يفتح أول رابط ويمكن نسخ بقية الروابط من نفس الخلية. لو الاستدراك أو التأجيل ما ذكرش بيانات تكفي لتحديد القطاع أو الأهلية، الخانات دي تفضل فاضية في ملف التأجيلات والاستدراكات، والصف يفضل خارج ملف الاستيراد العام لحد ما تتوافر البيانات.

ملف التعديلات يشمل إعلانات إعادة الطرح. لو التطبيق طابق التحديث بالإعلان الأصلي، يضيف صورة التحديث والصورة الأصلية في سطرين داخل Official Documents، ويحتفظ ببيانات الأصل للأعمدة اللي التحديث ما غيّرهاش، ويستخدم القيم الجديدة في الحقول المذكورة. الربط يعتمد على رابط الأصل أو تاريخ نشره والجهة، مع مراجعة رقم العملية أو موضوعها. لو المطابقة غير مؤكدة، تظهر ملاحظة في تفاصيل النتيجة ويظل صف التحديث ببياناته المتاحة.

## إيقاف الفحص

- اضغط **إيقاف الفحص** أثناء التشغيل عشان توقف الطلبات التالية. النتائج المكتملة تفضل متاحة للتنزيل في Excel وJSON. لو طلب وصل بالفعل لمزوّد OCR، ممكن يكمل عنده، ونتيجته المتأخرة بتتجاهل.

## إعادة فحص الأخطاء

بعد ظهور أخطاء أو نتائج جزئية، زر **إعادة فحص الأخطاء فقط** يعيد محاولة الصور وصفحات PDF اللي حصل فيها خطأ. لو صفحة الإعلان نفسها ما اتفتحتش، يعيد فتح الصفحة دي. النتائج السليمة تفضل في نفس الفحص، والعمليات المتطابقة في الصورة الجزئية بتظهر مرة واحدة. تقدري تغيّري المفتاح أو المزوّد قبل إعادة المحاولة. الزر مرتبط بجلسة الفحص السابقة، والملف المرفوع المطلوب لإعادة المحاولة يفضل متاح داخل الجلسة لمدة تصل لنصف ساعة بعد انتهاء الفحص.

الفحص بيستنى 3 ثوانٍ بين الصور. طلب Gemini ممكن يستنى الرد لحد 180 ثانية. لو المزوّد رجّع عطلًا مؤقتًا، التطبيق ينتظر قبل تكرار الطلب ويطبق المهلة التي طلبها المزوّد إذا كانت أطول. إعادة فحص الأخطاء تتيح محاولتين إضافيتين بعد 10 و25 ثانية على الأقل لكل مزوّد. لو الانتظار المطلوب للمحاولة التالية يتجاوز 90 ثانية، التطبيق يحترم المهلة ويقدر يستخدم مزوّد بديل متاح. الواجهة تعرض سبب الانتظار، وزر الإيقاف يقدر يلغي الانتظار قبل إرسال الطلب التالي.

تفاصيل الإعلان بتوضح سبب الفشل، مثل تعذّر تحميل الصورة، أو انتهاء مهلة المزوّد، أو HTTP 429 عند بلوغ حد الاستخدام، أو HTTP 503 عند تعذّر الخدمة مؤقتًا. حالة «استخراج جزئي» بتحتفظ بالصفوف المكتملة وتوضّح أي بيانات محتاجة مراجعة. لو الفحص الأول وقف قبل زيارة بعض الإعلانات، إعادة فحص الأخطاء بتتعامل مع الحالات المسجلة وتوضح إن اختيار اليوم ما اتفحصش بالكامل.

## الاختبارات

شغّل `python -m unittest discover -v` لتشغيل اختبارات الخادم. التغطية تشمل فلترة تاريخ النشر، وفحص إعلان واحد، وفحص الرابط ورفع الصور وPDF متعدد الصفحات، وإيقاف الفحص، وإعادة محاولة الحالات الفاشلة فقط، وتنزيل التأجيلات والاستدراكات في ملف مستقل، والتحقق من أعمدة التصدير وروابط المصدر وتصنيفات القطاعات والأهلية.

اختبارات OCR بتستخدم ردودًا تجريبية للتحقق من تعامل التطبيق مع الفشل والقراءة الجزئية والتصدير. تجربة دقة القراءة مع مزوّد حي تحتاج مفتاحًا صالحًا واستجابة من الخدمة.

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


## تشغيل PostgreSQL المحلي على جهازك

النظام مصمم يشتغل بقاعدة PostgreSQL مركزية على جهازك (أو سيرفر الشركة)، وSQLite للتجربة والتطوير بس.

### 1) المتطلبات
- PostgreSQL مثبّت وشغال على جهازك (الافتراضي `localhost:5432`).
- Python واعتماديات المشروع: `pip install -r requirements.txt`

### 2) إنشاء قاعدة البيانات والمستخدم
من `psql` كمستخدم مدير (postgres):
```sql
CREATE USER thesys_user WITH PASSWORD 'حط-كلمة-سر-قوية-هنا';
CREATE DATABASE thesys OWNER thesys_user;
```

### 3) ملف الإعدادات .env
انسخ `.env.example` باسم `.env` وحط كلمة السر الحقيقية عندك بس (الملف مستثنى من Git، ما ترفعوش أبدًا):
```
DATABASE_URL=postgresql://thesys_user:CHANGE_ME@localhost:5432/thesys
THE_SYSTEM_SECRET_KEY=نص-عشوائي-طويل
THE_SYSTEM_MASTER_KEY=
```
`THE_SYSTEM_MASTER_KEY` لتشفير مفاتيح API المحفوظة: ولّده مرة واحدة بـ`python -c "import infra; print(infra.generate_master_key())"` وحطه في `.env` بس.

### 4) فحص الاتصال وتهيئة الجداول
```bash
python scripts/db_check.py          # فحص الاتصال بس، برسائل عربية واضحة لو فيه مشكلة
python scripts/db_check.py --init   # إنشاء/تحديث الجداول (آمن يتكرر)
```

### 5) نقل البيانات الحالية من SQLite (لو عندك opportunities.db)
```bash
python scripts/migrate_sqlite_to_postgres.py --sqlite opportunities.db --init
```
النقل idempotent (يتكرر من غير تكرار) وبيتحقق من كل صف؛ أي صف ما اتنقلش بيظهر كخطأ صريح مش بيضيع في صمت.

### 6) تشغيل النظام
```bash
python run_local.py
```
وافتح `http://127.0.0.1:3000/dashboard`، واختار القسم، وادخل مفتاح API، واختار مصدر البيانات، واضغط بدء، وبعدين نزّل Excel. أول مرة: أنشئ حساب المدير من `POST /api/auth/bootstrap` أو من الواجهة، وبعدها تسجيل الدخول والصلاحيات (admin/operator/viewer) بتتفعّل تلقائيًا.

### 7) النسخ الاحتياطي والاستعادة
```bash
python scripts/backup.py --database-url "$DATABASE_URL" --out backups/
python scripts/restore.py --database-url "$DATABASE_URL" --in backups/<ملف-النسخة>
```
جرّب الاستعادة على قاعدة تجريبية الأول وتأكد من الأعداد قبل ما تعتمد عليها.

### 8) مشاكل شائعة
- **"PostgreSQL مش شغال"**: تأكد إن خدمة PostgreSQL شغالة وإن المنفذ 5432.
- **"كلمة السر غلط"**: راجع `DATABASE_URL` في `.env` وإن المستخدم `thesys_user` موجود.
- **"قاعدة البيانات مش موجودة"**: نفّذ خطوة إنشاء `thesys` في (2).
- **Docker اختياري**: `docker-compose.yml` موجود كبديل (app + worker + PostgreSQL + MinIO) لو حبيت تشغيل معزول، لكنه مش مطلوب لو PostgreSQL عندك محليًا.

## الأمان والترخيص وملاحظات المستودع

- **التشغيل الافتراضي محلي** على `127.0.0.1` من غير مصادقة. لو هتغيّر `HOST` لعنوان غير محلي (مثل `0.0.0.0`)، لازم تضبط متغير البيئة `THE_SYSTEM_API_TOKEN` أولًا: وقتها نقاط الفحص والتصدير والمراجعة والمزامنة بتطلب ترويسة `Authorization: Bearer <token>` (أو `X-API-Token`). التشغيل على عنوان غير محلي من غير رمز بيطبع تحذير أمني واضح عند البدء، لأن أي حد على الشبكة يقدر يوصل لنقاط التعديل والتصدير.
- **الترخيص:** المشروع من غير ملف LICENSE، يعني كل الحقوق محفوظة والاستخدام داخلي في الشركة بس لحد ما يتاخد قرار ترخيص صريح. تنبيه مهم: مكتبة PyMuPDF رخصتها AGPL، فقبل أي توزيع خارج الشركة لازم مراجعة قانونية أو استبدالها ببديل مثل pypdf.
- **بيانات الأدلة:** مجلد `docs/source-evaluation` فيه أدلة تقييم المصادر (حوالي 102 ملف) محفوظة في المستودع لأغراض التتبع والتدقيق وموسومة في `.gitattributes` كبيانات مولّدة. لو الحجم كبر، الأحسن نقلها لـ Git LFS أو نشرها كأصل في Release بدل تاريخ Git العادي.
- **هيكل الـREADME:** الملف كبير لأنه بيجمع التشغيل ومنهجية التقييم وجداول المصادر المختارة؛ تقسيمه لاحقًا لملفات `docs/` منفصلة (تشغيل، منهجية، مصادر) موصى به لكنه مؤجل لحد ما تستقر جداول المصادر.

## جودة البيانات والتحقق (Data Quality & Verification)

- كل مصدر له Authority Level حسب القسم والناشر وحالة التحقق، مع طريقة الاستخراج وآخر تحقق ومعدل نجاح، والتمييز بين مصدر مختبر فعليًا ومصدر مسجل فقط (`GET /api/quality/registry`).
- الزحف يسجل Crawl Coverage (مكتشف/معالج/فاشل/متخطى وصفحات Pagination)، والفحص لا يُعتبر مكتملًا مع صفحات غير معالجة.
- المحتوى الأصلي محفوظ بـHash وتاريخ جمع، وكل حقل مستخرج مربوط برابط المصدر والنص الداعم وبيانات الاستخراج (`GET /api/opportunities/<id>/provenance`).
- التحقق على مستوى الحقل لكل قسم يميز Missing وUnreadable وConflicting وUnverified، والقيم الأصلية والمطبّعة محفوظة معًا ولا تُخمّن الحقول الناقصة.
- المقارنة عبر المصادر تختار لكل حقل الدليل الأعلى سلطة لا الأغلبية، مع تسجيل التعارضات وتاريخ التحديثات وكل مراجع المصادر.
- Quality Score قابل للتفسير مع قواعد إلزامية لا يتجاوزها الـScore؛ النتائج Accepted أو Needs Review (حجز تلقائي، ليست مهمة مراجعة بشرية) أو Rejected، وغير المؤهل لا يدخل Excel النهائي.
- Golden Dataset من أدلة حقيقية (`golden_dataset.json`) وتقرير جودة مولّد بتشغيل فعلي في `docs/QUALITY_REPORT.md` (`python scripts/quality_report.py`) و`GET /api/quality/report`.

## تقليل تكلفة AI ولوحة الاستهلاك

- القواعد البرمجية أولًا، وAI فقط للمحتوى غير المنظم؛ فلترة قبل AI، وكاش ببصمة المحتوى (إعادة فحص غير المتغير لا تستهلك API)، وموديل اقتصادي افتراضيًا، وRetry محدود للأخطاء المؤقتة فقط.
- لوحة `/usage`: إجمالي الطلبات والتوكنز والتكلفة التقديرية ومعدل الكاش والفشل ومتوسط تكلفة الفرصة، وتفصيل حسب المزود والموديل والمستخدم والقسم والمصدر والمهمة والمرحلة، ورسوم زمنية، وميزانيات وتنبيهات 50/75/90/100% مع إيقاف عند التجاوز، وتصدير تقرير Excel. المدير يرى الكل والموظف يرى استهلاكه فقط. الأسعار قابلة للتحديث لكل مزود/موديل، والتكلفة الفعلية منفصلة عن التقديرية، ولا مفاتيح أو محتوى حساس في السجلات.

## PostgreSQL وقت التشغيل وتسجيل الدخول

- مخزن التشغيل يعمل على PostgreSQL عبر `DATABASE_URL` في `.env` (PostgreSQL المحلي على جهازك)؛ SQLite احتياطي صريح للتطوير/الاختبار فقط مع تحذير، ووضع الإنتاج يرفضه إلا بسماح صريح.
- واجهة دخول عربية RTL على `/login` (إنشاء أول مدير عند أول تشغيل)، وإدارة مستخدمين للمدير على `/admin/users`، وصلاحيات admin/operator/viewer على الصفحات والـAPIs، وجلسات آمنة (HttpOnly وSameSite وSecure في الإنتاج).
