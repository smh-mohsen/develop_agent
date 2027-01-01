"""Built-in prompt-engineering templates plus user templates.

A template is a title, a short description and a prompt body with
``{{placeholder}}`` slots.  The UI asks for each slot in a small form and
inserts the filled text into the composer, where the user can still edit
it before sending; nothing is auto-sent.  User templates live in the
shared settings (see webstore) and follow the same shape, with fields
derived from the placeholders in their body.
"""

import re

PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
MAX_TITLE_CHARS = 80
MAX_DESCRIPTION_CHARS = 200
MAX_BODY_CHARS = 8000
MAX_USER_TEMPLATES = 50


def _field(key, label, placeholder="", multiline=False, required=True):
    return {"key": key, "label": label, "placeholder": placeholder,
            "multiline": multiline, "required": required}


def _template(tid, title, description, body, fields):
    return {"id": tid, "title": title, "description": description,
            "body": body, "fields": fields, "builtin": True}


BUILTIN_TEMPLATES = [
    _template(
        "explain-code", "توضیح کد",
        "توضیح ساده و دقیق یک قطعه کد یا فایل، از کلیات تا جزئیات.",
        "این کد را توضیح بده: {{target}}\n\n"
        "به این ترتیب پیش برو:\n"
        "۱. در یک جمله بگو این کد چه کاری می‌کند و کجا استفاده می‌شود.\n"
        "۲. جریان اصلی اجرا را قدم‌به‌قدم شرح بده.\n"
        "۳. نکته‌های ظریف، فرض‌های پنهان و حالت‌های لبه‌ای را بگو.\n"
        "۴. اگر جایی مبهم یا پرریسک است صریح بگو، حدس نزن.\n"
        "سطح توضیح: {{level}}",
        [_field("target", "کد یا فایل", "مثلاً devagent/agent.py یا قطعه کد"),
         _field("level", "سطح توضیح", "مبتدی / متوسط / عمیق", required=False)]),
    _template(
        "review-code", "بازبینی کد",
        "مرور انتقادی تغییرات یا یک فایل و گزارش ریسک‌ها به ترتیب اهمیت.",
        "این را بازبینی کن: {{target}}\n\n"
        "مثل یک بازبین سخت‌گیر ولی منصف عمل کن. فقط مشکل واقعی گزارش کن، "
        "نه سلیقه. برای هر مورد بگو: کجا، چرا مشکل است، و اصلاح پیشنهادی. "
        "به ترتیب اهمیت بچین: باگ و امنیت اول، بعد کارایی، بعد خوانایی. "
        "اگر مشکلی نیست صریح بگو. کد را خودت تغییر نده، فقط گزارش بده.\n"
        "تمرکز ویژه: {{focus}}",
        [_field("target", "فایل، تغییر یا شاخه", "مثلاً تغییرات اخیر یا src/auth.py"),
         _field("focus", "تمرکز ویژه", "مثلاً امنیت، کارایی", required=False)]),
    _template(
        "fix-bug", "رفع باگ نظام‌مند",
        "پیدا کردن علت ریشه‌ای باگ با بازتولید و شواهد، نه حدس.",
        "این باگ را رفع کن:\n{{bug}}\n\n"
        "نظام‌مند پیش برو:\n"
        "۱. اول باگ را بازتولید کن یا شواهد دقیقش را از کد و لاگ پیدا کن.\n"
        "۲. علت ریشه‌ای را با مثال دقیق نشان بده، نه حدس.\n"
        "۳. کوچک‌ترین اصلاحی را بزن که علت را رفع می‌کند، نه نشانه را.\n"
        "۴. تست یا بررسی‌ای اجرا کن که ثابت کند باگ رفته و چیز دیگری نشکسته.\n"
        "رفتار مورد انتظار: {{expected}}",
        [_field("bug", "شرح باگ و نشانه‌ها", "چه اتفاقی می‌افتد؟", multiline=True),
         _field("expected", "رفتار مورد انتظار", "", multiline=True, required=False)]),
    _template(
        "write-tests", "نوشتن تست",
        "تست برای رفتار اصلی و حالت‌های لبه‌ای، با الگوی تست‌های موجود پروژه.",
        "برای این بخش تست بنویس: {{target}}\n\n"
        "اول تست‌های موجود پروژه را ببین و همان سبک و ابزار را ادامه بده. "
        "رفتار اصلی، حالت‌های لبه‌ای و مسیرهای خطا را پوشش بده. هر تست یک "
        "رفتار را بسنجد و نامش همان رفتار را بگوید. تست‌ها را اجرا کن و "
        "نتیجه واقعی را گزارش بده.\n"
        "موارد خاصی که حتماً باید پوشش داده شوند: {{cases}}",
        [_field("target", "تابع، فایل یا رفتار", ""),
         _field("cases", "موارد خاص", "", multiline=True, required=False)]),
    _template(
        "refactor-safely", "بازنویسی امن",
        "بهبود ساختار بدون تغییر رفتار، در قدم‌های کوچک و قابل برگشت.",
        "این بخش را بازنویسی کن: {{target}}\n"
        "هدف بهبود: {{goal}}\n\n"
        "قید اصلی: رفتار بیرونی نباید عوض شود. قدم‌های کوچک و جدا بزن و "
        "بعد از هر قدم تست‌های مربوط را اجرا کن. اگر تست کافی نیست اول "
        "برای رفتار فعلی تست بنویس. در پایان بگو چه چیزی عوض شد و چه "
        "چیزی عمداً دست نخورد.",
        [_field("target", "بخش مورد نظر", ""),
         _field("goal", "هدف بهبود", "مثلاً خوانایی، حذف تکرار، جداسازی مسئولیت")]),
    _template(
        "design-first", "طراحی پیش از کد",
        "اول طرح و گزینه‌ها و ریسک‌ها، بعد از تأیید من پیاده‌سازی.",
        "برای این کار اول طراحی کن، هنوز کد نزن:\n{{task}}\n\n"
        "خروجی طرح:\n"
        "۱. مسئله و قیدها در چند خط.\n"
        "۲. گزینه‌های ممکن با مزیت و هزینه هر کدام.\n"
        "۳. پیشنهاد تو و دلیلش.\n"
        "۴. فایل‌هایی که تغییر می‌کنند و ریسک‌ها و راه برگشت.\n"
        "۵. قدم‌های پیاده‌سازی به ترتیب.\n"
        "بعد از طرح منتظر تأیید من بمان.",
        [_field("task", "شرح کار", "", multiline=True)]),
    _template(
        "step-by-step", "استدلال قدم‌به‌قدم",
        "حل مسئله پیچیده با استدلال مرحله‌ای و بررسی هر قدم.",
        "این مسئله را قدم‌به‌قدم حل کن:\n{{problem}}\n\n"
        "هر قدم را جدا بنویس و درستی‌اش را همان‌جا بررسی کن. فرض‌ها را "
        "صریح بگو. اگر به دو راه رسیدی هر دو را مقایسه کن و دلیل انتخاب "
        "را بگو. در پایان جواب نهایی را جدا و روشن بنویس.",
        [_field("problem", "مسئله", "", multiline=True)]),
    _template(
        "expert-role", "نقش متخصص",
        "پاسخ از دید یک متخصص ارشد همان حوزه، با معیارهای واقعی آن حوزه.",
        "تو یک متخصص ارشد {{domain}} هستی با تجربه عملی در پروژه‌های واقعی.\n"
        "درخواست من:\n{{request}}\n\n"
        "با معیارهای همان حوزه جواب بده: راه‌حل عملی، ریسک‌ها، و چیزی که "
        "یک متخصص باتجربه حتماً چک می‌کند. از کلی‌گویی پرهیز کن و مثال "
        "مشخص بزن.",
        [_field("domain", "حوزه تخصص", "مثلاً امنیت وب، پایگاه داده، رابط کاربری"),
         _field("request", "درخواست", "", multiline=True)]),
    _template(
        "structured-output", "خروجی ساخت‌یافته",
        "خروجی در قالب دقیق و قابل پردازش، بدون متن اضافه.",
        "{{request}}\n\n"
        "خروجی را دقیقاً در این قالب بده و متن اضافه‌ای بیرون قالب ننویس:\n"
        "{{format}}\n"
        "اگر داده‌ای را نداری مقدارش را خالی بگذار و حدس نزن.",
        [_field("request", "درخواست", "", multiline=True),
         _field("format", "قالب خروجی", "مثلاً JSON با کلیدهای ... یا جدول با ستون‌های ...",
                multiline=True)]),
    _template(
        "few-shot", "ساخت مثال (Few-shot)",
        "یاد دادن قالب و سبک خروجی با چند نمونه ورودی و خروجی.",
        "می‌خواهم خروجی‌ها دقیقاً به سبک نمونه‌های زیر باشند.\n\n"
        "نمونه‌ها:\n{{examples}}\n\n"
        "حالا برای این ورودی، خروجی را با همان قالب و سبک بده:\n{{input}}\n"
        "فقط خروجی را بده، توضیح اضافه نده.",
        [_field("examples", "نمونه‌های ورودی و خروجی", "ورودی: ...\nخروجی: ...",
                multiline=True),
         _field("input", "ورودی تازه", "", multiline=True)]),
    _template(
        "self-critique", "خودبازبینی و راستی‌آزمایی",
        "انجام کار، بعد نقد و بررسی مستقل همان کار پیش از تحویل.",
        "{{task}}\n\n"
        "بعد از انجام کار، یک دور خودبازبینی مستقل انجام بده: فرض کن "
        "بازبین دیگری هستی و دنبال خطا، حالت لبه‌ای جاافتاده و ادعای "
        "بدون شاهد بگرد. هرچه پیدا کردی اصلاح کن و در پایان جدا گزارش "
        "بده چه چیزی را بررسی کردی و چه چیزی اصلاح شد. ادعای «درست است» "
        "را فقط با شاهد تست یا خروجی واقعی بگو.",
        [_field("task", "شرح کار", "", multiline=True)]),
    _template(
        "rubber-duck", "اشکال‌زدایی اردک پلاستیکی",
        "توضیح مسئله با صدای بلند و پرسش‌های راهنما تا علت خودش معلوم شود.",
        "می‌خواهم مسئله‌ام را با روش اردک پلاستیکی حل کنم. تو فقط پرسش "
        "دقیق بپرس و راه‌حل آماده نده، مگر خودم بخواهم.\n"
        "مسئله:\n{{problem}}\n\n"
        "از من بخواه انتظارم، رفتار واقعی و قدم‌های رسیدن به آن را "
        "توضیح بدهم و هر جا فرض پنهانی دیدی رویش سؤال کن.",
        [_field("problem", "مسئله", "", multiline=True)]),
]


def builtin_templates():
    """Deep-enough copies so callers cannot mutate the registry."""
    return [{**t, "fields": [dict(f) for f in t["fields"]]}
            for t in BUILTIN_TEMPLATES]


def placeholder_keys(body):
    keys = []
    for match in PLACEHOLDER_RE.finditer(body or ""):
        if match.group(1) not in keys:
            keys.append(match.group(1))
    return keys


def fields_for_body(body):
    """Form fields derived from a user template's placeholders."""
    return [_field(key, key, multiline=True) for key in placeholder_keys(body)]


def fill_template(body, values):
    """Replace {{key}} slots with values; unknown slots stay visible."""
    values = values or {}

    def replace(match):
        key = match.group(1)
        value = values.get(key)
        return str(value) if value is not None else match.group(0)

    return PLACEHOLDER_RE.sub(replace, body or "")


def validate_user_template(raw):
    """Clean one user template or raise ValueError (Persian, user-facing)."""
    if not isinstance(raw, dict):
        raise ValueError("قالب پرامپت معتبر نیست.")
    title = raw.get("title")
    description = raw.get("description", "")
    body = raw.get("body")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("عنوان قالب نمی‌تواند خالی باشد.")
    if len(title.strip()) > MAX_TITLE_CHARS:
        raise ValueError("عنوان قالب خیلی طولانی است.")
    if not isinstance(description, str) \
            or len(description.strip()) > MAX_DESCRIPTION_CHARS:
        raise ValueError("توضیح قالب خیلی طولانی است.")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("متن قالب نمی‌تواند خالی باشد.")
    if len(body) > MAX_BODY_CHARS:
        raise ValueError("متن قالب خیلی طولانی است.")
    tid = raw.get("id")
    if tid is not None and (not isinstance(tid, str) or not tid.strip()
                            or len(tid) > 64):
        raise ValueError("شناسهٔ قالب معتبر نیست.")
    return {"id": (tid or "").strip(), "title": title.strip(),
            "description": description.strip(), "body": body,
            "fields": fields_for_body(body), "builtin": False}


def validate_user_templates(raw_list):
    if not isinstance(raw_list, list):
        raise ValueError("فهرست قالب‌ها معتبر نیست.")
    if len(raw_list) > MAX_USER_TEMPLATES:
        raise ValueError(
            f"حداکثر {MAX_USER_TEMPLATES} قالب شخصی می‌توانید نگه دارید.")
    cleaned = []
    seen_ids = set()
    for raw in raw_list:
        template = validate_user_template(raw)
        if template["id"] in seen_ids and template["id"]:
            raise ValueError("دو قالب با شناسهٔ یکسان نمی‌شود ذخیره کرد.")
        seen_ids.add(template["id"])
        cleaned.append(template)
    return cleaned
