"""Arabic and Urdu script names in Latin letters, for gender.py.

The script leaves short vowels out ("محمد" is m-h-m-d), so common first names are looked
up in a small table, written from general knowledge. Other words are read letter by letter,
which is only a rough spelling.
"""

from __future__ import annotations

import re
import unicodedata

# A word of Arabic or Urdu letters and vowel marks; punctuation such as "۔" parts words.
ARABIC_WORD = re.compile(r"[\u0620-\u065f\u0670-\u06d3\u06d5-\u06dc\u06fa-\u06fc\u0750-\u077f]+")
_MARKS = re.compile(r"[\u0610-\u061a\u0621\u0640\u064b-\u065f\u0670\u06d6-\u06dc]")  # and hamza, tatweel
# The same letter as Arabic and Urdu keyboards write it.
_VARIANTS = str.maketrans("أإآٱىیےئۓکہۂۃةھؤں", "اااايييييكههههه" + "ون")

# Spelling and its Latin form, "|" between names.
_NAMES = """
محمد mohammad|احمد ahmed|علی ali|حسن hasan|حسین hussain|عمر umar|عثمان usman|ابوبکر abubakar|بلال bilal|
حمزہ hamza|زید zaid|زین zain|فیصل faisal|امام imam|سید syed|خالد khalid|ذیشان zeeshan|فہد fahad|
فرحان farhan|عمران imran|عرفان irfan|سلمان salman|عدنان adnan|رضوان rizwan|ریحان rehan|کامران kamran|
نعمان nauman|سفیان sufyan|ارسلان arslan|دانش danish|دانیال daniyal|طلحہ talha|طارق tariq|طاہر tahir|
عتیق atiq|عاطف atif|عاصم asim|عامر amir|امیر amir|آصف asif|عارف arif|کاشف kashif|شاہد shahid|
ساجد sajid|ماجد majid|واجد wajid|راشد rashid|خورشید khurshid|جنید junaid|نوید naveed|وحید waheed|
سعید saeed|مجید majeed|حمید hamid|حامد hamid|محمود mahmood|مسعود masood|داود dawood|یوسف yusuf|
یونس younus|یاسین yaseen|یاسر yasir|ابراہیم ibrahim|اسماعیل ismail|اسحاق ishaq|یعقوب yaqoob|
ایوب ayub|موسی musa|ہارون haroon|سلیمان sulaiman|آدم adam|نوح nooh|ادریس idris|
الیاس ilyas|اقبال iqbal|اکبر akbar|اکرم akram|اسلم aslam|اسلام islam|انور anwar|اشرف ashraf|
افضل afzal|اختر akhtar|اسد asad|اظہر azhar|اعظم azam|اعجاز ijaz|امجد amjad|ارشد arshad|
ارشاد irshad|انصاری ansari|ایاز ayaz|ایان ayan|بابر babar|بشیر bashir|پرویز parvez|تنویر tanveer|
توصیف tauseef|توفیق taufiq|ثاقب saqib|جاوید javed|جمال jamal|جمیل jameel|جواد jawad|حارث haris|
حذیفہ huzaifa|حنیف hanif|خلیل khalil|رحمان rahman|رحیم rahim|رشید rasheed|رضا raza|رفیق rafiq|
رئیس raees|زاہد zahid|زبیر zubair|ساحل sahil|سرفراز sarfaraz|سرور sarwar|سلیم saleem|سمیر sameer|
سہیل sohail|شاداب shadab|شاہ shah|شاہ رخ shahrukh|شاہرخ shahrukh|شبیر shabbir|شریف sharif|
شعیب shoaib|شکیل shakeel|شمیم shamim|شہباز shahbaz|شہزاد shahzad|صادق sadiq|صدام saddam|
صلاح salah|ظفر zafar|ظہیر zaheer|عابد abid|عادل adil|عبد abdul|عبدالله abdullah|عبداللہ abdullah|
عزیز aziz|عقیل aqeel|غلام ghulam|فاروق farooq|فرید farid|فضل fazal|فیاض fayaz|فیضان faizan|
فیروز firoz|قاسم qasim|کاظم kazim|کریم kareem|کلیم kaleem|مبارک mubarak|محسن mohsin|مدثر mudassir|
مزمل muzammil|مشتاق mushtaq|مصطفی mustafa|مصطفیٰ mustafa|معین moin|منصور mansoor|منیر muneer|
مہدی mehdi|نادر nadir|ناصر nasir|ندیم nadeem|نذیر nazir|نسیم naseem|نصیر naseer|نظام nizam|
نواز nawaz|نور noor|وسیم waseem|وقار waqar|وقاص waqas|ولید waleed|ہاشم hashim|ہمایوں humayun|
شایف shaif|باقر baqir|خان khan|شیخ shaikh|قریشی qureshi|صدیقی siddiqui|ملک malik|چودھری chaudhary|
فاطمہ fatima|عائشہ ayesha|آئشہ ayesha|خدیجہ khadija|مریم maryam|زینب zainab|رقیہ ruqaiya|
کلثوم kulsum|آمنہ amna|آسیہ asiya|حفصہ hafsa|صفیہ safiya|سمیہ sumaiya|اسماء asma|اسما asma|
عالیہ aliya|عافیہ afiya|عاصمہ asma|عنبرین ambreen|عروج urooj|عریشہ arisha|عظمیٰ uzma|عظمی uzma|
علیزہ aliza|عنایہ anaya|انعم anam|اقرا iqra|اقراء iqra|ارم iram|انیلا anila|انیقہ aniqa|
ایمان iman|بشریٰ bushra|بشری bushra|بسمہ bisma|تبسم tabassum|تحریم tehreem|ثنا sana|ثناء sana|
ثانیہ sania|ثمینہ samina|جویریہ javeria|حنا hina|حلیمہ halima|حرا hira|حمیرا humaira|خوشبو khushbu|
دعا dua|رابعہ rabia|رخسانہ rukhsana|رخسار rukhsar|رضیہ razia|روبینہ rubina|روشنی roshni|
ریشمہ reshma|زارا zara|زہرا zahra|زہرہ zahra|زینت zeenat|ساجدہ sajida|سائرہ saira|سارہ sara|سارا sara|
سدرہ sidra|سعدیہ sadia|سلمیٰ salma|سلمی salma|سلطانہ sultana|سمیرا sumaira|سنبل sumbul|
سیما seema|شازیہ shazia|شبانہ shabana|شبنم shabnam|شمائلہ shumaila|شگفتہ shagufta|شہناز shehnaz|
صائمہ saima|صبا saba|صدف sadaf|طاہرہ tahira|طوبیٰ tooba|طوبی tooba|عابدہ abida|عفت iffat|
فرح farah|فرحانہ farhana|فرزانہ farzana|فریحہ fariha|فریدہ farida|فوزیہ fozia|کنزہ kinza|کرن kiran|
لائبہ laiba|لبنیٰ lubna|لبنی lubna|ماریہ maria|ماہم maham|ماہ نور mahnoor|ماہنور mahnoor|مدیحہ madiha|
مسکان muskan|مصباح misbah|منیبہ muneeba|مہوش mehwish|مہرین mehreen|نادیہ nadia|نازیہ nazia|
نازنین nazneen|ناہید naheed|نبیلہ nabila|نجمہ najma|نرگس nargis|نسرین nasreen|نصرت nusrat|
نغمہ naghma|نمرہ nimra|نوشین nosheen|نیلم neelam|نیلوفر nilofar|وردہ warda|ہاجرہ hajra|ہما huma|
یاسمین yasmeen|یاسمن yasaman|اجالا ujala|اجالے ujala|بانو bano|بیگم begum|خاتون khatoon|
"""


def arabic_key(word: str) -> str:
    """One spelling for a word however it was typed: "فاطمة" and "فاطمہ" are the same."""
    return _MARKS.sub("", unicodedata.normalize("NFC", word)).translate(_VARIANTS)


ARABIC_NAMES = {
    arabic_key(spelling).replace(" ", ""): latin
    for spelling, latin in (entry.strip().rsplit(" ", 1) for entry in _NAMES.split("|") if entry.strip())
}

_LETTERS = dict(zip("ابپتٹثجچحخدڈذرڑزژسشصضطظعغفقكگلمنوهي",
    "a b p t t s j ch h kh d d z r r z zh s sh s z t z a gh f q k g l m n o h i".split()))  # fmt: skip  # noqa: SIM905


def arabic_letters(word: str) -> str:
    """A word read letter by letter: "سونيا" -> "sonia". Short vowels stay missing."""
    key = arabic_key(word)
    if key.endswith("ه"):  # a final "h" is said "a": "سونه" is "sona"
        key = key[:-1] + "ا"
    latin = "".join(_LETTERS.get(ch, "") for ch in key)
    if key.startswith("ي"):  # "y" at the start, not "i"
        latin = "y" + latin[1:]
    return latin
